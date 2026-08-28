"""Batch worknode rendering one plotly HTML report with per-metric trial overlays.

Structural model: ``amberstudio.worknodes.analysis.energyterms.PlotAll`` (batch
node, one self-contained HTML for the whole run, one artifact instance per
system).  ``plotly`` is a required amberscope dependency; the guard follows the amberscope/amberstudio
convention used by ``AnalysisHTMLReport``: probe with ``find_spec`` and raise a
clear ``ImportError`` in ``__init__`` rather than deferring to ``_run``, so a
force-install without dependencies still fails at construction time.

Degradation contract: a starved batch -- no system contributed a
``ScopeTrialSummaryCSV`` -- logs an error and writes a valid, explicitly empty
report.  It never raises.  This node is the last one in a long free-energy run and
``BaseScheduler._run_batch_node`` wraps it in no try/except, so raising here would
tear down ``pipeline.launch()`` after all the science had already been computed.
"""

from __future__ import annotations

import csv
import html
import logging
from importlib.util import find_spec
from pathlib import Path
from typing import Any, Optional

import pandas as pd

from amberstudio.artifacts import ArtifactContainer, BatchArtifacts
from amberstudio.primitives import dirpath_t
from amberstudio.worknodes import BaseBatchWorkNode, worknodehelper

from amberscope.analysis import SCHEMAS, metric_name, plot, split_labeled_metric
from amberscope.artifacts.analysis import ScopeTrialReportHTML, ScopeTrialSummaryCSV

__all__ = ("ScopeTrialReport",)


def _trace_label(env: str, trial: str, stage: str, lambda_value: str, ligand: str = "") -> str:
    """Build a legend label from the four provenance columns, plus any analysis label.

    ``ligand`` is the per-instance analysis label carried in the metric name rather
    than in the trial key -- the two ligands of a dual-topology edge share all four
    provenance columns, so without it their traces would be indistinguishable in
    the legend (and, worse, would land in the same ``_group_traces`` bucket).
    """
    parts = [part for part in (env, f"t{trial}" if trial else "", stage) if part]
    if lambda_value:
        parts.append(f"λ={lambda_value}")
    if ligand:
        parts.append(ligand)
    return " / ".join(parts) if parts else "unlabeled"


def _metric_titles() -> dict[str, tuple[str, str]]:
    """Return ``{metric_name: (title, axis_title)}`` from the schema registry.

    The collector builds metric names from the same registry, so a metric it can
    emit always has a label here.  Metrics from an artifact with no declared
    schema fall through to their raw name -- which is exactly the signal that
    something needs declaring.
    """
    titles: dict[str, tuple[str, str]] = {}
    for artifact_type, schema in SCHEMAS.items():
        prefix = getattr(artifact_type, "prefix", artifact_type.__name__)
        for metric in schema.metrics:
            titles[metric_name(prefix, metric)] = (metric.label, metric.axis_title)
    return titles


#: Built once at import: the registry is a module-level constant.
_METRIC_TITLES: dict[str, tuple[str, str]] = _metric_titles()


@worknodehelper(
    file_exists=True,
    input_artifact_types=(ScopeTrialSummaryCSV,),
    output_artifact_types=(ScopeTrialReportHTML,),
    need_all_input_artifacts=False,
)
class ScopeTrialReport(BaseBatchWorkNode):
    """Render one self-contained HTML report overlaying every trial per metric.

    Parameters
    ----------
    wnid : str
        Work node identifier.
    *args
        Positional arguments forwarded to :class:`BaseBatchWorkNode`.
    label : str, optional
        Short filename component so several reports can coexist in one run.
        ``None`` (default) writes ``scope-trial-report.html``; ``"rmsd"`` writes
        ``scope-trial-report_rmsd.html``.
    max_points_per_trace : int, default 5000
        Uniformly downsample any trace longer than this so the embedded HTML
        stays a reasonable size.
    **kwargs
        Keyword arguments forwarded to :class:`BaseBatchWorkNode`.

    Raises
    ------
    ImportError
        If ``plotly`` is not installed.
    ValueError
        If ``label`` is not a safe filename component, or
        ``max_points_per_trace`` is below 2.
    """

    def __init__(
        self,
        wnid: str,
        *args,
        label: Optional[str] = None,
        max_points_per_trace: int = 5000,
        **kwargs,
    ) -> None:
        super().__init__(wnid=wnid, *args, **kwargs)
        node_logger = self.node_logger or logging.getLogger(__name__)
        if find_spec("plotly") is None:
            err_msg = (
                "plotly is required by amberscope but is not importable. "
                "Cannot use this worknode. Reinstall with: pip install amberscope"
            )
            node_logger.error(err_msg)
            raise ImportError(err_msg)
        if label is not None and (not label or not label.replace("_", "").replace("-", "").isalnum()):
            err_msg = f"label must be a safe filename component. Got: {label!r}"
            node_logger.error(err_msg)
            raise ValueError(err_msg)
        if max_points_per_trace < 2:
            err_msg = f"max_points_per_trace must be >= 2. Got: {max_points_per_trace}"
            node_logger.error(err_msg)
            raise ValueError(err_msg)
        self.label = label
        self.max_points_per_trace = max_points_per_trace

    @staticmethod
    def _html_filename(label: Optional[str]) -> str:
        if label:
            return f"{ScopeTrialReportHTML.prefix}_{label}{ScopeTrialReportHTML.suffix}"
        return f"{ScopeTrialReportHTML.prefix}{ScopeTrialReportHTML.suffix}"

    @staticmethod
    def _read_summary(path: Path) -> list[dict[str, str]]:
        with path.open(newline="", encoding="utf-8") as handle:
            return [dict(row) for row in csv.DictReader(handle)]

    def _downsample(self, xs: list[float], ys: list[float]) -> tuple[list[float], list[float]]:
        if len(xs) <= self.max_points_per_trace:
            return xs, ys
        stride = len(xs) // self.max_points_per_trace + 1
        return xs[::stride], ys[::stride]

    def _group_traces(self, rows: list[dict[str, str]]) -> dict[str, dict[str, tuple[list[float], list[float]]]]:
        """Group long-format rows into ``{metric: {label: (x, y)}}``.

        Grouping is on the metric's **base** name, with any analysis label moved
        into the trace label instead.  Two ligands then share one card -- which is
        the comparison a dual-topology run is asking for -- while keeping distinct
        legend entries, and ``_METRIC_TITLES`` still resolves, since it is keyed by
        declared (unlabeled) names.
        """
        grouped: dict[str, dict[str, tuple[list[float], list[float]]]] = {}
        for row in rows:
            raw_metric = row.get("metric", "")
            if not raw_metric:
                continue
            metric, ligand = split_labeled_metric(raw_metric)
            label = _trace_label(
                row.get("env", ""),
                row.get("trial", ""),
                row.get("stage", ""),
                row.get("lambda", ""),
                ligand,
            )
            try:
                value = float(row["value"])
            except (KeyError, TypeError, ValueError):
                continue
            x_token = row.get("time_ps") or row.get("frame") or ""
            try:
                x_value = float(x_token)
            except ValueError:
                x_value = float(len(grouped.get(metric, {}).get(label, ([], []))[0]))
            xs, ys = grouped.setdefault(metric, {}).setdefault(label, ([], []))
            xs.append(x_value)
            ys.append(value)
        return grouped

    def _metric_plot_html(
        self,
        metric: str,
        traces: dict[str, tuple[list[float], list[float]]],
        *,
        include_plotlyjs: Any,
    ) -> str:
        """Render one metric's per-trial overlay through the public plot layer.

        The figure is built by :func:`amberscope.analysis.plot.timeseries` and
        serialized by :func:`amberscope.analysis.plot.figure_html`; this method
        only decides *what* is plotted.

        The tidy frame's ``metric`` column carries the **trial label**, not the
        metric name: this figure is already one metric, so the series it
        overlays are the trials, and ``timeseries`` draws one trace per distinct
        ``metric`` value.  The y-axis is therefore titled explicitly from
        ``SCHEMAS`` -- a trial label declares no unit.
        """
        title, axis_title = _METRIC_TITLES.get(metric, (metric, metric))
        if not traces:
            return plot.figure_html(plot.timeseries(None, title=title), include_plotlyjs=include_plotlyjs)

        pieces = []
        for label in sorted(traces):
            xs, ys = self._downsample(*traces[label])
            pieces.append(pd.DataFrame({"time_ps": xs, "value": ys, "metric": label}))
        figure = plot.timeseries(pd.concat(pieces, ignore_index=True), title=title)
        figure.update_yaxes(title_text=axis_title)
        return plot.figure_html(figure, include_plotlyjs=include_plotlyjs)

    def render_html(self, out_html: Path, system_csvs: dict[str, Path]) -> None:
        """Write the combined report for every system to ``out_html``."""
        out_html.parent.mkdir(parents=True, exist_ok=True)
        title = "Trial Analysis Report" if not self.label else f"Trial Analysis Report ({self.label})"
        parts: list[str] = [
            "<meta charset='utf-8'/>",
            f"<title>{html.escape(title)}</title>",
            "<style>",
            "body { font-family: sans-serif; margin: 16px; }",
            "h2 { margin-top: 28px; }",
            "h3 { margin-top: 12px; color: #333; }",
            "</style>",
            f"<h1>{html.escape(title)}</h1>",
        ]
        if not system_csvs:
            parts.append(
                "<p><strong>No analysis data.</strong> No system contributed a "
                f"{html.escape(ScopeTrialSummaryCSV.__name__)}: every upstream analysis node "
                "either failed, was gated out of the graph by its environment, or produced no "
                "usable observations. See the run log for the individual node errors.</p>"
            )
        first_plot = True
        for sysname in sorted(system_csvs):
            parts.append(f"<h2>{html.escape(sysname)}</h2>")
            grouped = self._group_traces(self._read_summary(system_csvs[sysname]))
            if not grouped:
                parts.append(f"<p>No plottable rows in {html.escape(system_csvs[sysname].name)}.</p>")
                continue
            for metric in sorted(grouped):
                parts.append(
                    self._metric_plot_html(
                        metric,
                        grouped[metric],
                        # `inline`, not `cdn`: this is one document for a whole
                        # run and is meant to be readable without a network.
                        # `AnalysisHTMLReport` keeps `cdn` for the opposite
                        # reason; the two are deliberately not unified.
                        include_plotlyjs=plot.BUNDLE_INLINE if first_plot else False,
                    )
                )
                first_plot = False
        out_html.write_text(
            "<!DOCTYPE html>\n<html>\n<head>\n"
            + "\n".join(parts[:5])
            + "\n</head>\n<body>\n"
            + "\n".join(parts[5:])
            + "\n</body>\n</html>\n",
            encoding="utf-8",
        )

    def _run(
        self,
        *args,
        cwd: dirpath_t,
        **kwargs,
    ) -> BatchArtifacts:
        """Render the batch report.

        A batch with no :class:`ScopeTrialSummaryCSV` input does **not** raise.  This
        node sits at the finish line of a long free-energy run, and analysis is a
        diagnostic side branch: raising here would propagate out of
        ``BaseScheduler._run_batch_node`` -- which has no try/except -- and kill
        ``pipeline.launch()`` after the science has already been computed.  Instead it
        logs an error and writes a valid, explicitly empty report.
        """
        del args, cwd, kwargs

        out_html = Path(self.work_dir, self._html_filename(self.label))
        if self.skippable and self._try_and_skip(out_html=out_html):
            return self.output_artifacts  # type: ignore[has-type]

        system_csvs: dict[str, Path] = {}
        for sysname, container in self.input_artifacts.items():
            summaries = container.get_as_list(ScopeTrialSummaryCSV.__name__)
            if summaries:
                system_csvs[sysname] = Path(summaries[0].filepath)

        if not system_csvs:
            self.node_logger.error(
                f"{self.id} received no {ScopeTrialSummaryCSV.__name__} inputs "
                f"(systems seen: {sorted(self.input_artifacts.keys())}). Every upstream "
                "analysis node failed, was gated out, or produced no observations. "
                "Writing an empty report rather than aborting the run."
            )

        self.render_html(out_html, system_csvs)
        self.output_artifacts = self.fill_output_artifacts(out_html=out_html)
        return self.output_artifacts

    def _try_and_skip(self, *, out_html: Path) -> bool:
        if not self.skippable:
            return False
        try:
            self.output_artifacts = self.fill_output_artifacts(out_html=out_html)
            self.node_logger.info(f"Skipped {self.id} WorkNode.")
            return True
        except (FileNotFoundError, ValueError) as exc:
            self.node_logger.debug(f"Can't skip {self.id}. Got: {exc}")
            return False

    def fill_output_artifacts(self, *, out_html: Path) -> BatchArtifacts:
        """Wrap the cross-trial overlay report as this batch node's declared output.

        Returns ``BatchArtifacts`` rather than a single ``ArtifactContainer`` because
        this is a :class:`~amberstudio.worknodes.BaseBatchWorkNode`: it renders once over
        every system in the batch.  A fresh
        :class:`~amberscope.artifacts.analysis.ScopeTrialReportHTML` instance is built per
        system so an in-place ``change_base_dir`` rebasing cannot alias across them.

        Raises ``FileNotFoundError`` when the HTML is absent.
        """
        if not out_html.exists():
            err_msg = f"Expected {self.__class__.__name__} output not found: {out_html}"
            self.node_logger.error(err_msg)
            raise FileNotFoundError(err_msg)
        # One fresh artifact instance per system: the HTML is global to the
        # batch, but in-place rebasing must not alias across systems.
        return BatchArtifacts(
            _id=self.id,
            data={
                sysname: ArtifactContainer(sysname, [ScopeTrialReportHTML(out_html)])
                for sysname in self.input_artifacts.keys()
            },
        )
