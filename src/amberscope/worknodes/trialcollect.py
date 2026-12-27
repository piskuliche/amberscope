"""Funnel worknode that rolls per-trial analysis outputs into trial-indexed CSVs.

``ScopeTrialCollector`` is the aggregation counterpart of the DAG injector: the
injector fans one analysis chain out per ``(target, window)``, and this node
funnels every one of those chains back into a single long-format CSV per system
plus a statistics table.

Structural model: ``amberstudio.worknodes.analysis.energyterms.CollectDataIntoCSV``.
Like that node it sets ``takes_multiple_artifacts`` / ``takes_multiple_nodes``
so the scheduler's ancestor-collision guard permits many predecessors emitting
the same artifact types.

Trial identity is **never** re-derived from node ids when a provenance mapping
is supplied: ``inject_analysis`` passes ``provenance={node_id: TrialKey}`` built
from the live ``LambdaMDRun``/``MDRun`` instances.  The wnid regex fallback
exists only for hand-wired graphs.

What counts as an observable is **not** decided here
----------------------------------------------------

It is declared once in :mod:`amberscope.analysis.schema` and read by both this
node and the HTML report.  This node used to promote any float-parsable column
to a metric, which turned ``acceptor_index`` and ``donor_resid`` -- atom
identifiers -- into plotted, averaged pseudo-observables.

Every observable is emitted as a **dense per-frame series**
-----------------------------------------------------------

Event tables only carry rows for frames in which an event occurred.  Collecting
them as-is meant a frame with zero H-bonds was *excluded* from the average
rather than contributing a ``0``, so the reported mean answered "mean count
given at least one H-bond" and was systematically over-estimated.  Counts are
now left-merged onto the trial's real frame axis and zero-filled
(:func:`amberscope.analysis.frames.densify_counts`).

Consequences of that fix, stated plainly because they change published numbers:

* ``n`` in :class:`ScopeTrialStatsCSV` now counts **frames**, not events.
* Zero-event frames are included in every mean, standard deviation and CI.
* Means and confidence intervals for event-derived metrics therefore **drop**
  relative to the previous output.  That drop is the bug being fixed, not a
  regression.
* Magnitudes (``distance_angstrom``, ``angle_deg``) are no longer collected at
  all.  They are undefined on a frame with no event, so averaging them answers
  a conditional question; they remain in the raw CSVs and appear as report
  detail panels.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Optional, Sequence

import pandas as pd

from amberstudio.artifacts import ArtifactContainer
from amberstudio.artifacts.analysis import (
    BindingSiteRMSDDataFile,
    LigandRMSDDataFile,
    ProteinLigandHBondCSVFile,
    ProteinRMSDDataFile,
)
from amberstudio.artifacts.baseartifact import BaseArtifact
from amberstudio.primitives import WorkNodeRunningError, dirpath_t
from amberstudio.worknodes import BaseFunnelWorkNode, worknodehelper
from amberstudio.worknodes.analysis.common import write_csv_rows

from amberscope.analysis import (
    DAT_VALUE_COLUMN,
    FRAME_COLUMNS,
    ROW_SCOPE_FRAME,
    ROW_SCOPE_OPAQUE,
    ROW_SCOPE_REDUCTION,
    AnalysisSchema,
    OutputRef,
    analysis_label_for,
    frame_index,
    labeled_prefix,
    metric_name,
    read_frame_source,
    read_series,
    read_table,
    schema_for,
    union_frame_index,
    write_manifest,
)
from amberscope.artifacts.analysis import (
    ScopeLigandPoseRMSDDataFile,
    LigandRotatableBondDihedralsCSVFile,
    ProteinLigandSaltBridgeCSVFile,
    ProteinLigandWaterBridgeCSVFile,
    ScopeTrialStatsCSV,
    ScopeTrialSummaryCSV,
    WatpocketCSVFile,
)

__all__ = ("ScopeTrialCollector", "SUMMARY_HEADER", "STATS_HEADER")

#: Column contract of :class:`ScopeTrialSummaryCSV`.
SUMMARY_HEADER: tuple[str, ...] = (
    "env",
    "trial",
    "stage",
    "lambda",
    "metric",
    "frame",
    "time_ps",
    "value",
)

#: Column contract of :class:`ScopeTrialStatsCSV`.
STATS_HEADER: tuple[str, ...] = (
    "env",
    "trial",
    "stage",
    "lambda",
    "metric",
    "n",
    "mean",
    "std",
    "sem",
    "ci_low",
    "ci_high",
    "trial_spread_std",
    "trial_spread_range",
)


_TIME_SERIES_DAT_TYPES: tuple[type, ...] = (
    LigandRMSDDataFile,
    ScopeLigandPoseRMSDDataFile,
    ProteinRMSDDataFile,
    BindingSiteRMSDDataFile,
)

#: CSV inputs that can actually contribute a trial metric, per
#: :data:`amberscope.analysis.schema.SCHEMAS`.  The block summaries, the RMSF
#: table, the contact-frequency tables and the wide ProLIF matrix are *not*
#: here: they are already reduced over frames, carry no ``frame``/``time_ps``
#: axis, and never produced a single row.  They stay available as raw artifacts
#: and are plotted directly by ``AnalysisHTMLReport``.
#:
#: ``LigandRotatableBondDihedralsCSVFile`` is declared even though it
#: contributes no metric, so the collector can log the deliberate omission at
#: INFO instead of silently ignoring a real input.
_CSV_TYPES: tuple[type, ...] = (
    ProteinLigandHBondCSVFile,
    ProteinLigandSaltBridgeCSVFile,
    ProteinLigandWaterBridgeCSVFile,
    LigandRotatableBondDihedralsCSVFile,
    WatpocketCSVFile,
)


@dataclass(frozen=True)
class _Observation:
    """A single long-format row before it is serialized."""

    env: str
    trial: str
    stage: str
    lambda_value: str
    metric: str
    frame: str
    time_ps: str
    value: float

    def as_row(self) -> list[str]:
        """Render this observation as one ``SUMMARY_HEADER``-ordered row of strings."""
        return [
            self.env,
            self.trial,
            self.stage,
            self.lambda_value,
            self.metric,
            self.frame,
            self.time_ps,
            f"{self.value:.6f}",
        ]


def _as_float(token: Any) -> Optional[float]:
    """Return ``token`` as a finite float, or ``None`` when it is not numeric."""
    if token is None:
        return None
    text = str(token).strip()
    if text == "" or text.lower() in ("nan", "none"):
        return None
    try:
        value = float(text)
    except ValueError:
        return None
    return value if math.isfinite(value) else None


def _format_frame(token: Any) -> str:
    """Render a frame number as a bare integer string, or ``""``."""
    value = _as_float(token)
    if value is None:
        return "" if token is None else str(token)
    return str(int(value))


def _format_time(token: Any) -> str:
    """Render a time in ps, matching the ``.dat`` series' float text."""
    value = _as_float(token)
    if value is None:
        return "" if token is None else str(token)
    return str(float(value))


def _student_t_ppf(confidence_level: float, dof: int) -> float:
    """Two-sided Student-t critical value, falling back to the normal quantile."""
    if dof < 1:
        return float("nan")
    try:
        from scipy.stats import t as student_t

        return float(student_t.ppf((1.0 + confidence_level) / 2.0, df=dof))
    except ImportError:  # pragma: no cover - scipy is an amberstudio dependency
        return 1.959963984540054


@worknodehelper(
    file_exists=True,
    input_artifact_types=_TIME_SERIES_DAT_TYPES + _CSV_TYPES,
    output_artifact_types=(ScopeTrialSummaryCSV, ScopeTrialStatsCSV),
    need_all_input_artifacts=False,
)
class ScopeTrialCollector(BaseFunnelWorkNode):
    """Roll per-trial, per-window analysis outputs into two CSVs per system.

    Parameters
    ----------
    wnid : str
        Work node identifier.
    *args
        Positional arguments forwarded to :class:`BaseFunnelWorkNode`.
    provenance : Mapping[str, Mapping[str, Any]], optional
        ``{predecessor_node_id: {"env":..., "trial":..., "stage":...,
        "lambda":...}}``.  Supplied by ``inject_analysis``; when a predecessor
        is absent from the mapping the node falls back to parsing its id.
    confidence_level : float, default 0.95
        Two-sided confidence level used for the per-(trial, metric) interval.
    **kwargs
        Keyword arguments forwarded to :class:`BaseFunnelWorkNode`.

    Raises
    ------
    ValueError
        If ``confidence_level`` is not strictly inside ``(0, 1)``.

    Notes
    -----
    ``.dat`` inputs are read as ``frame time_ps value`` series and contribute
    the artifact ``prefix`` as the metric name.

    ``.csv`` inputs are consumed according to the artifact's declared
    :class:`~amberscope.analysis.schema.AnalysisSchema`.  Only declared metrics
    are emitted: a ``count`` metric becomes a **dense** per-frame count, with
    frames that produced no event contributing ``0``; identifier and magnitude
    columns are never emitted.  An artifact with no declared schema falls back
    to the old float-column auto-discovery and logs a warning naming it, so the
    gap in :data:`amberscope.analysis.schema.SCHEMAS` is visible rather than
    silent.

    Frame-less CSVs are skipped and logged; aggregate statistics are computed
    here from the long rows instead.
    """

    takes_multiple_artifacts = True
    takes_multiple_nodes = True

    def __init__(
        self,
        wnid: str,
        *args,
        provenance: Optional[Mapping[str, Mapping[str, Any]]] = None,
        confidence_level: float = 0.95,
        **kwargs,
    ) -> None:
        super().__init__(wnid=wnid, *args, **kwargs)
        if not 0.0 < confidence_level < 1.0:
            raise ValueError(f"confidence_level must be within (0, 1). Got: {confidence_level}")
        self.confidence_level = confidence_level
        self.provenance: dict[str, dict[str, Any]] = {
            node_id: dict(entry) for node_id, entry in (provenance or {}).items()
        }

    # ------------------------------------------------------------------ paths

    def _summary_path(self, sysname: str) -> Path:
        return self.work_dir / f"{ScopeTrialSummaryCSV.prefix}_{sysname}{ScopeTrialSummaryCSV.suffix}"

    def _stats_path(self, sysname: str) -> Path:
        return self.work_dir / f"{ScopeTrialStatsCSV.prefix}_{sysname}{ScopeTrialStatsCSV.suffix}"

    # ------------------------------------------------------------- provenance

    def trial_key_for(self, node_id: str) -> dict[str, str]:
        """Return the ``env``/``trial``/``stage``/``lambda`` labels for a predecessor.

        Parameters
        ----------
        node_id : str
            Identifier of the predecessor work node.

        Returns
        -------
        dict[str, str]
            All four labels, using ``""`` for anything that could not be
            determined.
        """
        entry = self.provenance.get(node_id, {})
        if entry:
            return {
                "env": str(entry.get("env", "") or ""),
                "trial": str(entry.get("trial", "") if entry.get("trial") is not None else ""),
                "stage": str(entry.get("stage", "") or ""),
                "lambda": str(entry.get("lambda", entry.get("lambda_value", "")) or ""),
            }
        return self._parse_node_id(node_id)

    @staticmethod
    def _parse_node_id(node_id: str) -> dict[str, str]:
        """Best-effort recovery of trial identity from a work node id."""
        from amberscope.injection.selectors import parse_trial_wnid

        parsed = parse_trial_wnid(node_id)
        return {
            "env": parsed[1] or "",
            "trial": "" if parsed[0] is None else str(parsed[0]),
            "stage": "",
            "lambda": "",
        }

    # ---------------------------------------------------------------- parsing

    def _rows_from_series(
        self,
        series: pd.DataFrame,
        column: str,
        metric: str,
        key: Mapping[str, str],
    ) -> list[_Observation]:
        """Turn a dense ``frame``/``time_ps``/``column`` table into observations."""
        observations: list[_Observation] = []
        for record in series.to_dict(orient="records"):
            value = _as_float(record.get(column))
            if value is None:
                continue
            observations.append(
                _Observation(
                    env=key["env"],
                    trial=key["trial"],
                    stage=key["stage"],
                    lambda_value=key["lambda"],
                    metric=metric,
                    frame=_format_frame(record.get("frame")),
                    time_ps=_format_time(record.get("time_ps")),
                    value=value,
                )
            )
        return observations

    def _observations_from_csv(
        self,
        path: Path,
        prefix: str,
        key: Mapping[str, str],
        *,
        artifact_type: type,
        schema: Optional[AnalysisSchema],
        index: Optional[pd.DataFrame],
    ) -> list[_Observation]:
        """Extract the declared metrics from one analysis CSV.

        Every metric is read through
        :func:`amberscope.analysis.load.read_series`, which is the package's
        single definition of "this output as a timeseries": it dispatches on the
        declared dialect, densifies counts against ``index`` and leaves
        magnitudes alone.  The collector used to re-implement that dispatch, and
        that duplication is how it and ``AnalysisHTMLReport`` came to disagree
        about whether a frame with no event contributes ``0``.

        Parameters
        ----------
        path : Path
            The CSV to read.
        prefix : str
            The artifact's filename prefix, used to build metric names.
        key : Mapping[str, str]
            The trial's ``env``/``trial``/``stage``/``lambda`` labels.
        artifact_type : type
            The emitting artifact class.  Passed explicitly so the loader never
            has to re-resolve it from the filename.
        schema : AnalysisSchema, optional
            Its declared schema.  ``None`` means the artifact has no schema at
            all and the legacy auto-discovery is used instead.
        index : pandas.DataFrame, optional
            The trial's frame axis.  ``count`` metrics are densified against it
            so zero-event frames contribute ``0``.
        """
        if schema is None:
            table = read_frame_source(path)
            if table is None or table.empty or not all(column in table.columns for column in FRAME_COLUMNS):
                self.node_logger.info(
                    f"{self.id} skipping '{path.name}': no per-frame ('frame', 'time_ps') columns to aggregate."
                )
                return []
            return self._observations_by_auto_discovery(table, path, prefix, key)

        ref = OutputRef(path=path, artifact_type=artifact_type, schema=schema)
        observations: list[_Observation] = []
        for metric in schema.metrics:
            series = read_series(ref, metric=metric.name, index=index)
            if series is None:
                continue
            observations.extend(self._rows_from_series(series, "value", metric_name(prefix, metric), key))
        return observations

    def _observations_by_auto_discovery(
        self,
        table: pd.DataFrame,
        path: Path,
        prefix: str,
        key: Mapping[str, str],
    ) -> list[_Observation]:
        """Legacy every-numeric-column extraction, for artifacts with no schema.

        This is the behaviour that turned ``acceptor_index`` into a metric.  It
        is kept only so an artifact nobody has declared yet still contributes
        *something*, and it logs a warning naming the artifact so the gap in
        :data:`amberscope.analysis.schema.SCHEMAS` is visible.
        """
        self.node_logger.warning(
            f"{self.id} has no declared schema for '{path.name}' (prefix '{prefix}'). "
            "Falling back to treating every numeric column as a metric, which promotes "
            "atom and residue indices to pseudo-observables. Declare it in "
            "amberscope.analysis.schema.SCHEMAS."
        )
        observations: list[_Observation] = []
        for column in table.columns:
            if column in FRAME_COLUMNS:
                continue
            if not any(_as_float(value) is not None for value in table[column]):
                continue
            observations.extend(self._rows_from_series(table, column, f"{prefix}:{column}", key))
        return observations

    def _observations_from_artifact(
        self,
        artifact: BaseArtifact,
        key: Mapping[str, str],
        index: Optional[pd.DataFrame] = None,
    ) -> list[_Observation]:
        path = Path(artifact.filepath)
        # Derived from the *path*, not from `artifact.name`, so the collector and
        # `load.OutputRef` name a labeled series identically -- `discover` only ever
        # has a path, and two derivations of one grammar drift apart.
        base_prefix = getattr(artifact, "prefix", type(artifact).__name__)
        prefix = labeled_prefix(base_prefix, analysis_label_for(path, base_prefix))
        schema = schema_for(artifact)

        # Declared-but-deliberately-empty scopes, handled before the suffix
        # dispatch so an opaque artifact (PNG / HTML / PDB) is reported as
        # "known, contributes nothing" rather than as an unsupported input --
        # and, crucially, can never reach the every-numeric-column fallback,
        # which exists only for artifacts with *no* schema at all.
        if schema is not None and schema.row_scope == ROW_SCOPE_OPAQUE:
            self.node_logger.info(
                f"{self.id} '{path.name}' is declared opaque "
                f"(content type '{schema.content_type or 'unknown'}'); it is not tabular "
                "and contributes no trial metric by design."
            )
            return []
        if schema is not None and schema.row_scope == ROW_SCOPE_REDUCTION:
            self.node_logger.info(
                f"{self.id} '{path.name}' is declared as already reduced over frames; "
                "it carries no time axis and contributes no trial metric by design."
            )
            return []

        if path.suffix == ".dat":
            # `read_table` owns the whitespace-`.dat` dialect (`#` comments,
            # `sep=r"\s+"`, the declared column names). Parsing it by hand here
            # was a second definition of the same file format.
            table = read_table(path, type(artifact))
            if table is None:
                self.node_logger.info(f"{self.id} skipping '{path.name}': not readable as a per-frame series.")
                return []
            return self._rows_from_series(table, DAT_VALUE_COLUMN, prefix, key)
        if path.suffix == ".csv":
            if schema is not None and not schema.metrics:
                self.node_logger.info(
                    f"{self.id} '{path.name}' is declared with no trial metric by design "
                    "(a mean over every torsion of a ligand is not a meaningful quantity). "
                    "Its columns remain available to the HTML report as detail panels."
                )
                return []
            return self._observations_from_csv(
                path,
                prefix,
                key,
                artifact_type=type(artifact),
                schema=schema,
                index=index,
            )
        self.node_logger.info(f"{self.id} ignoring unsupported input '{path.name}'.")
        return []

    # ------------------------------------------------------------ frame axis

    @staticmethod
    def _trial_signature(key: Mapping[str, str]) -> tuple[str, str, str, str]:
        return (key["env"], key["trial"], key["stage"], key["lambda"])

    def _build_frame_index(
        self,
        signature: tuple[str, str, str, str],
        node_ids: Sequence[str],
    ) -> Optional[pd.DataFrame]:
        """Build one trial's ``frame``/``time_ps`` axis from its predecessors.

        Predecessors are keyed by ``node_id``, but a trial's RMSD node and its
        H-bond node are *different* nodes sharing one trial key -- so the axis
        cannot be derived from any single predecessor and has to be assembled
        here, before any densification can happen.

        Returns
        -------
        pandas.DataFrame or None
            ``None`` when the trial has no source carrying a frame axis at all.
        """
        dense: list[Path] = []
        events: list[Path] = []
        for node_id in node_ids:
            for artifact in self.input_artifacts[node_id]:
                path = Path(artifact.filepath)
                if path.suffix not in (".dat", ".csv"):
                    continue
                schema = schema_for(artifact)
                if schema is not None and schema.row_scope == ROW_SCOPE_FRAME:
                    dense.append(path)
                else:
                    events.append(path)

        index = frame_index(*dense)
        if index is not None:
            return index

        index = union_frame_index(events)
        if index is not None:
            self.node_logger.warning(
                f"{self.id} trial {signature} has no frame-dense source (no RMSD series, no "
                "watpocket table). Inferring the frame axis from the union of its event "
                "tables instead. Trailing frames in which nothing happened cannot be "
                "recovered this way, so per-frame counts for this trial may still be "
                "biased upward."
            )
        return index

    def collect_observations(self) -> list[_Observation]:
        """Flatten every predecessor's outputs into dense long-format observations.

        Two passes, because densification needs a frame axis that no single
        predecessor owns: pass one groups predecessors by trial and builds each
        trial's frame axis, pass two emits the observations against it.
        """
        source_epochs = getattr(self, "_source_epochs", {}) or {}
        node_ids = sorted(
            self.input_artifacts.keys(),
            key=lambda nid: (source_epochs.get(nid) if source_epochs.get(nid) is not None else math.inf, nid),
        )

        # Pass 1 -- one frame axis per trial, not per predecessor.
        keys: dict[str, dict[str, str]] = {node_id: self.trial_key_for(node_id) for node_id in node_ids}
        nodes_by_trial: dict[tuple[str, str, str, str], list[str]] = {}
        for node_id in node_ids:
            nodes_by_trial.setdefault(self._trial_signature(keys[node_id]), []).append(node_id)
        indices = {
            signature: self._build_frame_index(signature, trial_nodes)
            for signature, trial_nodes in nodes_by_trial.items()
        }

        # Pass 2 -- emit, densifying every count against its trial's axis.
        observations: list[_Observation] = []
        contributed: set[str] = set()
        seen: set[str] = set()
        for node_id in node_ids:
            key = keys[node_id]
            index = indices[self._trial_signature(key)]
            for artifact in self.input_artifacts[node_id]:
                type_name = type(artifact).__name__
                seen.add(type_name)
                rows = self._observations_from_artifact(artifact, key, index)
                if rows:
                    contributed.add(type_name)
                observations.extend(rows)

        silent = sorted(seen - contributed)
        if silent:
            self.node_logger.info(
                f"{self.id} received these input types but collected no rows from them: "
                f"{silent}. This is expected for reductions (block summaries, occupancy "
                "tables) and for dihedrals, which declare no trial metric."
            )
        return observations

    # ------------------------------------------------------------- statistics

    def build_stats_rows(self, observations: Sequence[_Observation]) -> list[list[str]]:
        """Compute per-(trial, metric) statistics plus trial-to-trial spread."""
        groups: dict[tuple[str, str, str, str, str], list[float]] = {}
        for obs in observations:
            groups.setdefault((obs.env, obs.trial, obs.stage, obs.lambda_value, obs.metric), []).append(obs.value)

        means: dict[tuple[str, str, str, str, str], float] = {}
        stats: dict[tuple[str, str, str, str, str], tuple[int, float, float, float, float, float]] = {}
        for group_key, values in groups.items():
            n = len(values)
            mean = sum(values) / n
            if n > 1:
                variance = sum((v - mean) ** 2 for v in values) / (n - 1)
                std = math.sqrt(variance)
                sem = std / math.sqrt(n)
                half_width = _student_t_ppf(self.confidence_level, n - 1) * sem
            else:
                std = 0.0
                sem = 0.0
                half_width = 0.0
            means[group_key] = mean
            stats[group_key] = (n, mean, std, sem, mean - half_width, mean + half_width)

        # Trial-to-trial spread of the per-trial means, within (env, stage, lambda, metric).
        across_trials: dict[tuple[str, str, str, str], list[float]] = {}
        for (env, _trial, stage, lambda_value, metric), mean in means.items():
            across_trials.setdefault((env, stage, lambda_value, metric), []).append(mean)

        rows: list[list[str]] = []
        for group_key in sorted(stats):
            env, trial, stage, lambda_value, metric = group_key
            n, mean, std, sem, ci_low, ci_high = stats[group_key]
            trial_means = across_trials[(env, stage, lambda_value, metric)]
            if len(trial_means) > 1:
                spread_mean = sum(trial_means) / len(trial_means)
                spread_std = math.sqrt(sum((m - spread_mean) ** 2 for m in trial_means) / (len(trial_means) - 1))
                spread_range = max(trial_means) - min(trial_means)
            else:
                spread_std = 0.0
                spread_range = 0.0
            rows.append(
                [
                    env,
                    trial,
                    stage,
                    lambda_value,
                    metric,
                    str(n),
                    f"{mean:.6f}",
                    f"{std:.6f}",
                    f"{sem:.6f}",
                    f"{ci_low:.6f}",
                    f"{ci_high:.6f}",
                    f"{spread_std:.6f}",
                    f"{spread_range:.6f}",
                ]
            )
        return rows

    # -------------------------------------------------------------------- run

    def _run(
        self,
        *args,
        cwd: dirpath_t,
        sysname: str,
        **kwargs,
    ) -> ArtifactContainer:
        """Aggregate every predecessor's analysis outputs for one system.

        Returns
        -------
        ArtifactContainer
            One :class:`ScopeTrialSummaryCSV` and one :class:`ScopeTrialStatsCSV`.

        Raises
        ------
        WorkNodeRunningError
            If no predecessor contributed a single usable observation.
        """
        del args, cwd, kwargs

        summary_path = self._summary_path(sysname)
        stats_path = self._stats_path(sysname)
        if self.skippable and self._try_and_skip(sysname, summary_path=summary_path, stats_path=stats_path):
            return self.output_artifacts  # type: ignore[has-type]

        observations = self.collect_observations()
        if not observations:
            err_msg = (
                f"{self.id} produced no observations for system '{sysname}'. "
                f"Predecessors: {sorted(self.input_artifacts.keys())}. "
                "The usual causes are that every predecessor analysis node failed, or that "
                "environment gating in `inject_analysis` left this leg with nothing to collect. "
                "Injected analysis nodes carry `fails_system=False` by default, so this failure "
                "is contained: `ScopeTrialReport` will still emit an empty report."
            )
            self.node_logger.error(err_msg)
            raise WorkNodeRunningError(err_msg)

        write_csv_rows(summary_path, list(SUMMARY_HEADER), [obs.as_row() for obs in observations])
        write_csv_rows(stats_path, list(STATS_HEADER), self.build_stats_rows(observations))
        self.node_logger.info(
            f"{self.id} wrote {len(observations)} observations for '{sysname}' to {summary_path.name}."
        )

        self.output_artifacts = self.fill_output_artifacts(sysname, summary_path=summary_path, stats_path=stats_path)
        return self.output_artifacts

    def _try_and_skip(self, sysname: str, *, summary_path: Path, stats_path: Path) -> bool:
        if not self.skippable:
            return False
        try:
            self.output_artifacts = self.fill_output_artifacts(
                sysname, summary_path=summary_path, stats_path=stats_path
            )
            self.node_logger.info(f"Skipped {self.id} WorkNode.")
            return True
        except (FileNotFoundError, ValueError) as exc:
            self.node_logger.debug(f"Can't skip {self.id}. Got: {exc}")
            return False

    def fill_output_artifacts(
        self,
        sysname: str,
        *,
        summary_path: Path,
        stats_path: Path,
    ) -> ArtifactContainer:
        """Resolve both collected CSVs and describe them in a scope manifest.

        The manifest is *derived* from the artifacts assembled here, so it is
        regenerated on every call -- including the ``_try_and_skip`` call, which
        keeps a completed node skippable.
        """
        for path in (summary_path, stats_path):
            if not path.exists():
                err_msg = f"Expected {self.__class__.__name__} output not found: {path}"
                self.node_logger.error(err_msg)
                raise FileNotFoundError(err_msg)
        artifacts: list[Any] = [ScopeTrialSummaryCSV(summary_path), ScopeTrialStatsCSV(stats_path)]
        container = ArtifactContainer(sysname, artifacts)
        write_manifest(self.work_dir, container, sysname=sysname, node_id=self.id)
        return container
