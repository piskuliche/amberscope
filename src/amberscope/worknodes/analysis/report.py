"""The per-system analysis dashboard: plots only, no tables.

Issue ATTMOS/amberscope#7 -- "the report includes plots of things like (hbond
acceptor id) which is not super helpful" -- had one root cause and several
siblings, all downstream of the same gap: nothing declared which columns of an
analysis CSV are observables.  That declaration now lives in
:mod:`amberscope.analysis.schema`, and this module reads its labels and units
instead of hardcoding string literals beside each card.

Two deliberate decisions this module encodes:

* **The report is all plots.** The previous version had 24 cards, 12 of them raw
  ``DataFrame.to_html`` dumps -- an event table truncated to its first 50 rows
  answers no question a plot does not answer better.  Per-event specifics stay
  in the raw CSV artifacts on disk, which are uploaded alongside the report.
* **Counts densify, magnitudes do not.**  H-bond *counts* are plotted against
  the trial's full frame axis so a frame with no H-bond plots at ``0`` rather
  than vanishing.  H-bond *distances* are not: a frame with no H-bond has no
  distance, so they appear as a pooled geometry histogram over the events that
  exist.  See :mod:`amberscope.analysis.schema`.

This module owns **no** reading, no plotting and no rendering of its own.  It
reads through :mod:`amberscope.analysis.load`, builds figures with the
primitives in :mod:`amberscope.analysis.plot`, and serializes them with
:func:`amberscope.analysis.plot.figure_html`.  What is left here is the part
that is genuinely report-specific: which cards exist, in what order, how each
one degrades when its input is absent, and the HTML shell around them.
"""

import base64
import html
import logging
from importlib.util import find_spec
from pathlib import Path
from typing import Any, Iterable, Optional

import numpy as np
import pandas as pd

from amberstudio.artifacts import ArtifactContainer
from amberstudio.artifacts.analysis import (
    BindingSiteRMSDBlockSummaryCSVFile,
    BindingSiteRMSDDataFile,
    BindingSiteRMSFBlockSummaryCSVFile,
    BindingSiteRMSFCSVFile,
    LigandRMSDBlockSummaryCSVFile,
    LigandRMSDDataFile,
    ProteinLigandHBondBlockSummaryCSVFile,
    ProteinLigandHBondCSVFile,
    ProteinRMSDBlockSummaryCSVFile,
    ProteinRMSDDataFile,
)
from amberstudio.primitives import dirpath_t, filepath_t
from amberstudio.worknodes import BaseSingleWorkNode, worknodehelper

from amberscope.analysis import (
    axis_title_for,
    column_for,
    densify_counts,
    frame_index,
    label_for,
    load,
    metric_name,
    plot,
    schema_for,
)
from amberscope.artifacts.analysis import (
    ScopeLigandPoseRMSDBlockSummaryCSVFile,
    ScopeLigandPoseRMSDDataFile,
    AnalysisReportHTML,
    ContactBarcodePlotPNG,
    ContactFrequencyBlockSummaryCSVFile,
    ContactFrequencySummaryCSVFile,
    LigandRotatableBondDihedralDiagramsCSVFile,
    LigandRotatableBondDihedralsCSVFile,
    ProLIFContactsCSVFile,
    ProLIFLigNetworkHTML,
    ProteinLigandSaltBridgeCSVFile,
    ProteinLigandWaterBridgeCSVFile,
    WatpocketCSVFile,
)

__all__ = ("AnalysisHTMLReport",)

logger = logging.getLogger(__name__)

#: The four RMSD series, in the order they are drawn on the shared axis.
_RMSD_SERIES: tuple[tuple[str, type, type], ...] = (
    ("ligand", LigandRMSDDataFile, LigandRMSDBlockSummaryCSVFile),
    ("ligand_pose", ScopeLigandPoseRMSDDataFile, ScopeLigandPoseRMSDBlockSummaryCSVFile),
    ("protein", ProteinRMSDDataFile, ProteinRMSDBlockSummaryCSVFile),
    ("binding_site", BindingSiteRMSDDataFile, BindingSiteRMSDBlockSummaryCSVFile),
)

#: The three interaction event tables that share the "counts over time" card.
_INTERACTION_SERIES: tuple[tuple[str, type], ...] = (
    ("hbonds", ProteinLigandHBondCSVFile),
    ("salt_bridges", ProteinLigandSaltBridgeCSVFile),
    ("water_bridges", ProteinLigandWaterBridgeCSVFile),
)

#: Watpocket's canonical count column, and the historical name it replaced.
_WATPOCKET_COUNT_COLUMNS = ("water_count", "total_count")

#: Height, in pixels, of the stacked per-torsion panels.  Full-width cards keep
#: the default height :mod:`amberscope.analysis.plot` gives them.
_PANEL_HEIGHT = 300


def _read_artifact_path(input_artifacts: ArtifactContainer, artifact_name: str) -> Optional[Path]:
    """Return a resolved artifact path if the optional artifact is present.

    Reads through ``get_as_list`` rather than ``__getitem__``: the latter returns a
    *list* once two artifacts of one class arrive, and ``Path(list)`` raises an
    opaque ``TypeError``.  That fan-in is not supposed to reach this node -- one
    report is built per (target, window, ligand) precisely so each class arrives
    once, and the scheduler's ancestor guard rejects the alternative before ``_run``
    is entered -- so this is a legibility backstop, not a supported mode.
    """
    matches = input_artifacts.get_as_list(artifact_name)
    if not matches:
        return None
    if len(matches) > 1:
        logger.error(
            f"{artifact_name}: {len(matches)} artifacts arrived where one was expected "
            f"({', '.join(Path(match.filepath).name for match in matches)}). Using the first. "
            "A report is built per ligand; this means two ligands' chains fanned into one report."
        )
    return Path(matches[0].filepath)


def _missing_html(message: str) -> str:
    """Return a small escaped placeholder when a report section has no data."""
    return f"<p>{html.escape(message)}</p>"


def _png_to_data_uri(path: Path) -> str:
    """Encode a PNG file as a ``data:`` URI so the report stays self-contained."""
    encoded = base64.b64encode(path.read_bytes()).decode("ascii")
    return f"data:image/png;base64,{encoded}"


def _iframe_srcdoc(path: Path, *, height: int = 700) -> str:
    """Embed an HTML asset inline via ``iframe srcdoc``."""
    srcdoc = html.escape(path.read_text(encoding="utf-8"))
    return (
        f'<iframe srcdoc="{srcdoc}" '
        f'style="width:100%; height:{height}px; border:1px solid #ddd; border-radius:8px;"></iframe>'
    )


def _read_artifact_table(path: Optional[Path], artifact_type: type) -> Optional[pd.DataFrame]:
    """Read one analysis output through the public loader.

    :func:`amberscope.analysis.load.read_table` dispatches on the artifact's
    declared dialect rather than on the filename suffix, so the report no longer
    needs a ``.dat`` reader and a ``.csv`` reader of its own -- the two private
    helpers that used to disagree with :class:`ScopeTrialCollector` about how a
    file is parsed.  It returns ``None`` (never raises) for a missing, empty or
    unreadable file, which is exactly the degradation contract each card wants.
    """
    return None if path is None else load.read_table(path, artifact_type)


def _shared_metric_unit(artifact_types: Iterable[type]) -> str:
    """Return the unit every artifact's primary metric declares, or ``""``.

    A card that overlays several artifacts on one y-axis needs a title none of
    them owns alone.  Taking the *unit* from the schema -- rather than spelling
    it out beside the card, which is how ``"RMSD (Å)"`` and ``"Å"`` came to
    drift apart -- keeps the axis honest when the declarations agree and
    unlabelled when they do not.
    """
    units = {
        schema.metrics[0].unit
        for artifact_type in artifact_types
        if (schema := schema_for(artifact_type)) is not None and schema.metrics
    }
    return next(iter(units)) if len(units) == 1 else ""


def _shared_column_unit(artifact_types: Iterable[type], column: str) -> str:
    """Return the unit every artifact declares for ``column``, or ``""``."""
    units = {
        declared.unit for artifact_type in artifact_types if (declared := column_for(artifact_type, column)) is not None
    }
    return next(iter(units)) if len(units) == 1 else ""


def _titled(text: str, unit: str) -> str:
    """Return ``"text (unit)"``, or just ``text`` when the unit is unknown."""
    return f"{text} ({unit})" if unit else text


def _primary_metric_name(artifact_type: type) -> str:
    """Return the long-format metric name of an artifact's primary metric."""
    schema = schema_for(artifact_type)
    if schema is None or not schema.metrics:
        return artifact_type.__name__
    return metric_name(getattr(artifact_type, "prefix", artifact_type.__name__), schema.metrics[0])


def _tidy(series: dict[str, pd.DataFrame], *, value_columns: Optional[dict[str, str]] = None) -> pd.DataFrame:
    """Stack ``{trace name: per-frame table}`` into what :func:`plot.timeseries` reads.

    The tidy contract is ``frame | time_ps | metric | value``; ``metric`` is the
    trace identity, so one stacked frame draws every trace of a card.
    """
    pieces = []
    for name, frame in series.items():
        value_column = (value_columns or {}).get(name, "value")
        pieces.append(frame.rename(columns={value_column: "value"}).assign(metric=name))
    return pd.concat(pieces, ignore_index=True)


# --------------------------------------------------------------------- cards
#
# Every card below is a thin wrapper: pick the rows, hand them to a
# `plot.*` primitive, correct the axis titles the primitive cannot know
# (a column several artifacts declare with different units has no
# context-free title), and serialize with `plot.figure_html`.  None of them
# builds a `go.Figure` by hand except `_torsion_trace_plot_html`, which is
# documented where it is defined.


def _rmsd_overlay_html(series: dict[str, pd.DataFrame], bundle: plot.PlotlyBundle) -> str:
    """One plot, one trace per RMSD selection, on a shared time axis.

    One card rather than one per series: the whole point of the RMSDs is to
    compare them, which separate y-scales prevent.
    """
    if not series:
        return _missing_html("No RMSD series found.")
    figure = plot.timeseries(_tidy(series), title="RMSD")
    figure.update_yaxes(
        title_text=_titled("RMSD", _shared_metric_unit(dat_type for _name, dat_type, _block in _RMSD_SERIES))
    )
    return plot.figure_html(figure, bundle)


def _block_convergence_html(blocks: dict[str, pd.DataFrame], bundle: plot.PlotlyBundle) -> str:
    """Error-bar plot of per-block means, one trace per metric.

    Replaces three block-summary tables.  ``x`` is the block **midpoint in
    frames**, ``y`` is ``block_mean``, and the whiskers are the half-width of
    the Student-t interval carried in ``ci_low``/``ci_high``.  A drifting series
    shows up here as a trend across blocks; a converged one does not.

    The midpoint, rather than the ordinal ``block_index``, is what puts
    convergence on the trajectory's own scale: it answers *when* a series
    drifted, and it keeps several metrics comparable when their block counts
    differ.  ``plot.errorbars`` plots an existing column, so the midpoint is
    derived here; the generic per-artifact plotter in
    :mod:`amberscope.analysis.plot` falls back to ``block_index`` because it
    cannot assume the frame columns are present.
    """
    if not blocks:
        return _missing_html("No block summaries found.")
    required = {"block_start_frame", "block_end_frame", "block_mean"}
    usable = {name: frame for name, frame in blocks.items() if required.issubset(frame.columns)}
    if not usable:
        return _missing_html("Block summaries carried no per-block columns.")
    stacked = pd.concat(
        [
            frame.assign(
                series=name,
                block_midpoint_frame=0.5
                * (frame["block_start_frame"].astype(float) + frame["block_end_frame"].astype(float)),
            )
            for name, frame in usable.items()
        ],
        ignore_index=True,
    )
    figure = plot.errorbars(
        stacked, x="block_midpoint_frame", y="block_mean", overlay="series", title="Block convergence"
    )
    figure.update_xaxes(title_text="Block midpoint (frame)")
    figure.update_yaxes(
        title_text=_titled(
            "Block mean",
            _shared_column_unit((block_type for _name, _dat, block_type in _RMSD_SERIES), "block_mean"),
        )
    )
    return plot.figure_html(figure, bundle)


def _rmsf_html(
    rmsf: Optional[pd.DataFrame],
    rmsf_blocks: Optional[pd.DataFrame],
    bundle: plot.PlotlyBundle,
) -> str:
    """Per-residue RMSF bars in sequence order, with block-derived whiskers.

    Ordered by ``resid``, not by magnitude: a bar chart sorted by value
    scrambles the sequence, which is the axis that makes a flexible loop legible
    as a *contiguous region* rather than a set of unrelated tall bars.
    """
    if rmsf is None or not {"resid", "rmsf_angstrom"}.issubset(rmsf.columns):
        return _missing_html("Binding-site RMSF file not found.")

    plot_df = rmsf.sort_values("resid").copy()
    if "resname" in plot_df.columns:
        plot_df["residue_label"] = plot_df["resname"].astype(str) + " " + plot_df["resid"].astype(str)
    else:
        plot_df["residue_label"] = plot_df["resid"].astype(str)

    error_column: Optional[str] = None
    if rmsf_blocks is not None and {"resid", "ci_low", "ci_high"}.issubset(rmsf_blocks.columns):
        half_width = (
            rmsf_blocks.assign(_half=0.5 * (rmsf_blocks["ci_high"].astype(float) - rmsf_blocks["ci_low"].astype(float)))
            .groupby("resid", as_index=True)["_half"]
            .first()
        )
        aligned = plot_df["resid"].map(half_width)
        if aligned.notna().any():
            plot_df["_half_width"] = aligned.fillna(0.0)
            error_column = "_half_width"

    figure = plot.bars(
        plot_df,
        x="residue_label",
        y="rmsf_angstrom",
        error=error_column,
        orientation="v",
        title=label_for(BindingSiteRMSFCSVFile, default="Binding-site RMSF"),
    )
    # `residue_label` is built here, so no schema declares it; the sequence axis
    # it stands for is `resid`, which does.
    figure.update_xaxes(title_text=axis_title_for(BindingSiteRMSFCSVFile, "resid", default="Residue"))
    return plot.figure_html(figure, bundle)


def _interaction_counts_html(counts: dict[str, pd.DataFrame], bundle: plot.PlotlyBundle) -> str:
    """The plot issue #7 is really asking for: interaction counts over time.

    Every trace is densified against the trial's frame axis, so a frame with no
    interaction of a given kind plots at ``0`` rather than being skipped.  This
    is the card that replaces "a plot of hbond acceptor id".
    """
    drawn = {name: dataframe for name, dataframe in counts.items() if dataframe is not None and not dataframe.empty}
    if not drawn:
        return _missing_html("No protein-ligand interaction tables found.")
    figure = plot.timeseries(
        _tidy(drawn, value_columns={name: name for name in drawn}),
        title="Protein-ligand interaction counts",
    )
    figure.update_yaxes(
        title_text=_titled(
            "Interactions", _shared_metric_unit(artifact_type for _name, artifact_type in _INTERACTION_SERIES)
        )
    )
    return plot.figure_html(figure, bundle)


def _contact_occupancy_html(summary: Optional[pd.DataFrame], bundle: plot.PlotlyBundle, *, top_n: int) -> str:
    """Ranked horizontal bar of contact occupancy."""
    if summary is None or not {"contact_label", "occupancy_percent"}.issubset(summary.columns):
        return _missing_html("Contact frequency summary file not found.")
    # `plot.bars` preserves row order, so the ranking is expressed as a sort
    # rather than as a plotly `categoryorder`.
    ranked = summary.sort_values("occupancy_percent", ascending=True).tail(top_n)
    figure = plot.bars(ranked, x="occupancy_percent", y="contact_label", orientation="h", title="Contact occupancy")
    return plot.figure_html(figure, bundle)


def _contact_stability_html(blocks: Optional[pd.DataFrame], bundle: plot.PlotlyBundle, *, top_n: int) -> str:
    """Heatmap of per-block contact occupancy: contact x block, colored by mean.

    Replaces the contact block-summary table.  A contact that is present early
    and gone late reads instantly here and not at all in a table of numbers.
    """
    required = {"contact_label", "block_index", "block_mean"}
    if blocks is None or not required.issubset(blocks.columns):
        return _missing_html("Contact frequency block summary not found.")
    ranked = blocks.groupby("contact_label")["block_mean"].mean().sort_values(ascending=False).head(top_n)
    if ranked.empty:
        return _missing_html("Contact frequency block summary carried no blocks.")
    selected = blocks[blocks["contact_label"].isin(ranked.index)]
    figure = plot.heatmap(
        selected,
        index="contact_label",
        columns="block_index",
        values="block_mean",
        title="Contact occupancy stability",
        zmin=0.0,
        zmax=1.0,
    )
    return plot.figure_html(figure, bundle)


def _hbond_geometry_html(hbonds: Optional[pd.DataFrame], bundle: plot.PlotlyBundle) -> str:
    """2D histogram of H-bond distance against angle.

    This is the per-event "specifics" the deleted 50-row table was gesturing at,
    surfaced as the shape of the distribution instead.  Pooled across all
    donor-acceptor pairs; see the plan's open question about splitting it
    per-interaction.
    """
    if hbonds is None or not {"distance_angstrom", "angle_deg"}.issubset(hbonds.columns):
        return _missing_html("Protein-ligand hydrogen-bond file not found.")
    figure = plot.joint_distribution(hbonds, "distance_angstrom", "angle_deg", bins=40, title="Hydrogen-bond geometry")
    # Both column names are declared by more than one artifact with different
    # units, so the primitive has no context-free title for them; this is the
    # only place that knows the rows came from the H-bond table.
    figure.update_xaxes(title_text=axis_title_for(ProteinLigandHBondCSVFile, "distance_angstrom"))
    figure.update_yaxes(title_text=axis_title_for(ProteinLigandHBondCSVFile, "angle_deg"))
    return plot.figure_html(figure, bundle)


def _watpocket_html(watpocket: Optional[pd.DataFrame], bundle: plot.PlotlyBundle) -> str:
    """Pocket water count over time -- against ``time_ps`` now that it exists."""
    if watpocket is None:
        return _missing_html("WatPocket CSV not found.")
    count_col = next((name for name in _WATPOCKET_COUNT_COLUMNS if name in watpocket.columns), None)
    if count_col is None:
        return _missing_html("WatPocket CSV carried no water-count column.")
    figure = plot.timeseries(
        _tidy(
            {_primary_metric_name(WatpocketCSVFile): watpocket},
            value_columns={_primary_metric_name(WatpocketCSVFile): count_col},
        ),
        title=label_for(WatpocketCSVFile, default="Pocket water count"),
    )
    return plot.figure_html(figure, bundle)


def _torsion_density_plot_html(
    dataframe: pd.DataFrame,
    *,
    title: str,
    bin_width_deg: float = 5.0,
    bundle: Optional[plot.PlotlyBundle] = None,
) -> str:
    """Render a normalized torsion-density curve over the full dihedral range."""
    nbins = max(int(np.ceil(360.0 / bin_width_deg)), 1)
    figure = plot.distribution(
        dataframe,
        "angle_deg",
        bins=nbins,
        range=(-180.0, 180.0),
        density=True,
        title=title,
    )
    figure.update_layout(height=_PANEL_HEIGHT)
    figure.update_xaxes(title_text=axis_title_for(LigandRotatableBondDihedralsCSVFile, "angle_deg"))
    return plot.figure_html(figure, bundle)


def _torsion_trace_plot_html(
    dataframe: pd.DataFrame,
    *,
    title: str,
    bundle: Optional[plot.PlotlyBundle] = None,
) -> str:
    """Render the torsion angle against time.

    The marginal density alone cannot distinguish "the torsion hopped between
    two rotamers" from "it sat between them"; this trace can.

    This is the one card that is **not** expressed through a ``plot.*``
    primitive.  :func:`amberscope.analysis.plot.timeseries` draws
    ``mode="lines"`` with no way to ask for markers, and a wrapped dihedral
    drawn as a line gets a spurious full-height stroke every time it crosses the
    +-180 discontinuity -- which is precisely the rotamer transition the panel
    exists to show.  ``plot.py`` works around the same gap the same way, inside
    its private ``_torsion_plots``.  Layout, axis titles and rendering still come
    from the public layer.
    """
    import plotly.graph_objects as go

    x_col = "time_ps" if "time_ps" in dataframe.columns else "frame"
    figure = go.Figure(
        go.Scatter(x=dataframe[x_col], y=dataframe["angle_deg"], mode="markers", marker=dict(size=3), name=title)
    )
    figure.update_layout(
        title=title,
        xaxis_title=axis_title_for(LigandRotatableBondDihedralsCSVFile, x_col),
        yaxis_title=axis_title_for(LigandRotatableBondDihedralsCSVFile, "angle_deg"),
        height=_PANEL_HEIGHT,
        showlegend=False,
        **plot.LAYOUT,
    )
    figure.update_yaxes(range=[-180.0, 180.0])
    return plot.figure_html(figure, bundle)


@worknodehelper(
    file_exists=True,
    input_artifact_types=(
        LigandRMSDDataFile,
        LigandRMSDBlockSummaryCSVFile,
        ScopeLigandPoseRMSDDataFile,
        ScopeLigandPoseRMSDBlockSummaryCSVFile,
        ProteinRMSDDataFile,
        ProteinRMSDBlockSummaryCSVFile,
        BindingSiteRMSDDataFile,
        BindingSiteRMSDBlockSummaryCSVFile,
        ProLIFContactsCSVFile,
        ProLIFLigNetworkHTML,
        ContactFrequencySummaryCSVFile,
        ContactFrequencyBlockSummaryCSVFile,
        ContactBarcodePlotPNG,
        ProteinLigandHBondCSVFile,
        ProteinLigandHBondBlockSummaryCSVFile,
        ProteinLigandSaltBridgeCSVFile,
        ProteinLigandWaterBridgeCSVFile,
        BindingSiteRMSFCSVFile,
        BindingSiteRMSFBlockSummaryCSVFile,
        LigandRotatableBondDihedralsCSVFile,
        LigandRotatableBondDihedralDiagramsCSVFile,
    ),
    optional_artifact_types=(WatpocketCSVFile,),
    output_artifact_types=(AnalysisReportHTML,),
    enforce_output_types=False,
    # Every card degrades to a placeholder on its own (`_missing_html`), and
    # `_run` still raises when *nothing* usable arrives -- so demanding all 19
    # inputs bought no safety while making the node unrunnable on two graphs
    # that are entirely legitimate:
    #
    # * **Block summaries are conditional.** `ContactFrequencyBlockSummaryCSVFile`,
    #   `LigandRMSDBlockSummaryCSVFile`, `BindingSiteRMSFBlockSummaryCSVFile` and
    #   their siblings are only written when the producing node runs with
    #   `block_average=True`, and `AnalysisSpec.block_average` defaults to False.
    #   So the *default* injected graph never emits half of this tuple.
    # * **Environment gating drops producers.** `inject_analysis` keeps only the
    #   factories a target's environment can support, so a ligand-only binder leg
    #   reaches this node with just `LigandRMSDDataFile`.
    #
    # Demanding all 19 meant only `TrajectoryAnalysisFlow` -- which hand-wires
    # every producer with block averaging on -- could ever satisfy the contract.
    need_all_input_artifacts=False,
)
class AnalysisHTMLReport(BaseSingleWorkNode):
    """Render one self-contained, plots-only HTML dashboard per system.

    Parameters
    ----------
    wnid : str
        Work node identifier.
    *args
        Positional arguments forwarded to :class:`BaseSingleWorkNode`.
    top_n_contacts : int, default 20
        How many contacts to keep in the occupancy bar and the stability
        heatmap, ranked by mean occupancy.
    torsion_bin_width_deg : float, default 5.0
        Bin width of the per-torsion density curves.
    **kwargs
        Keyword arguments forwarded to :class:`BaseSingleWorkNode`.

    Raises
    ------
    ImportError
        If ``plotly`` is not installed.
    ValueError
        If ``top_n_contacts`` is below 1 or ``torsion_bin_width_deg`` is outside
        ``(0, 360]``.

    Notes
    -----
    The report contains no HTML tables.  Per-event specifics live in the raw CSV
    artifacts this node consumes, which remain on disk and are uploaded by
    ``ScopeS3AnalysisBackup`` alongside the report.
    """

    def __init__(
        self,
        wnid: str,
        *args,
        label: Optional[str] = None,
        top_n_contacts: int = 20,
        torsion_bin_width_deg: float = 5.0,
        **kwargs,
    ) -> None:
        super().__init__(wnid=wnid, *args, **kwargs)
        node_logger = self.node_logger or logging.getLogger(__name__)
        if label is not None and (not label or not label.replace("_", "").replace("-", "").isalnum()):
            err_msg = f"label must be a safe filename component. Got: {label!r}"
            node_logger.error(err_msg)
            raise ValueError(err_msg)
        self.label = label
        if find_spec("plotly") is None:
            err_msg = (
                "plotly is required by amberscope but is not importable. "
                "Cannot use this worknode. Reinstall with: pip install amberscope"
            )
            node_logger.error(err_msg)
            raise ImportError(err_msg)
        if top_n_contacts < 1:
            err_msg = f"top_n_contacts must be >= 1. Got: {top_n_contacts}"
            node_logger.error(err_msg)
            raise ValueError(err_msg)
        if not 0 < torsion_bin_width_deg <= 360:
            err_msg = f"torsion_bin_width_deg must be within (0, 360]. Got: {torsion_bin_width_deg}"
            node_logger.error(err_msg)
            raise ValueError(err_msg)
        self.top_n_contacts = top_n_contacts
        self.torsion_bin_width_deg = torsion_bin_width_deg
        self.skippable = False

    def resolve_output_html_name(self, sysname: str) -> str:
        """Return the system-specific report filename.

        ``label`` disambiguates several reports for one system. ``inject_analysis``
        creates one report per ``(target, window)``, and every one of them writes
        for the same ``sysname`` -- without a label they all resolve to
        ``analysis-report_<sys>.html``, so the flow's ``leaf`` (a
        ``WorkNodeDummy``, which copies every input artifact into its own work
        directory) would clobber one window's report with another's.

        The ``(prefix, suffix)`` pair is unchanged either way, so
        ``ArtifactRegistry.create_instance_by_filename`` still resolves the
        labelled name to :class:`AnalysisReportHTML`.
        """
        stem = f"{sysname}_{self.label}" if self.label else sysname
        return f"{AnalysisReportHTML.prefix}_{stem}{AnalysisReportHTML.suffix}"

    def resolve_output_html_path(self, sysname: str) -> Path:
        """Return the system-specific report filename in this work directory."""
        if self.work_dir is None:
            return Path(self.resolve_output_html_name(sysname))
        return self.work_dir / self.resolve_output_html_name(sysname)

    def _torsion_panels_html(
        self,
        torsions: Optional[pd.DataFrame],
        diagrams: Optional[pd.DataFrame],
        bundle: plot.PlotlyBundle,
    ) -> str:
        """One panel per torsion: structure diagram, density, and angle vs time."""
        if torsions is None or "torsion_label" not in torsions.columns:
            return _missing_html("Ligand rotatable-bond dihedral outputs not found.")

        diagram_lookup: dict[str, str] = {}
        if diagrams is not None and {"torsion_label", "svg"}.issubset(diagrams.columns):
            diagram_lookup = {
                row["torsion_label"]: row["svg"] for _, row in diagrams.drop_duplicates("torsion_label").iterrows()
            }

        panels: list[str] = []
        for torsion_label in dict.fromkeys(torsions["torsion_label"].tolist()):
            torsion_df = torsions.loc[torsions["torsion_label"] == torsion_label].copy()
            bond_label = torsion_df["bond_label"].iloc[0] if "bond_label" in torsion_df.columns else torsion_label
            svg_html = diagram_lookup.get(torsion_label, "<p>Diagram not available.</p>")
            title = f"{torsion_label} ({bond_label})"
            density_html = _torsion_density_plot_html(
                torsion_df,
                title=title,
                bin_width_deg=self.torsion_bin_width_deg,
                bundle=bundle,
            )
            trace_html = _torsion_trace_plot_html(
                torsion_df,
                title=f"{title} over time",
                bundle=bundle,
            )
            panels.append(
                f"""
                <div class="torsion-panel">
                  <h3>{html.escape(str(torsion_label))}</h3>
                  <div class="torsion-diagram">{svg_html}</div>
                  <div class="torsion-plot">{density_html}</div>
                  <div class="torsion-plot">{trace_html}</div>
                </div>
                """
            )
        return "".join(panels) if panels else _missing_html("Ligand rotatable-bond dihedral outputs not found.")

    def _run(
        self,
        *,
        cwd: dirpath_t,
        sysname: str,
        binpath: Optional[filepath_t] = None,
        **kwargs,
    ) -> Any:
        del cwd, binpath, kwargs

        out_html = self.resolve_output_html_path(sysname)
        if self.skippable and self._try_and_skip(sysname, out_html=out_html):
            return self.output_artifacts  # type: ignore[has-type]

        paths = {
            name: _read_artifact_path(self.input_artifacts, name)
            for name in (
                "LigandRMSDDataFile",
                "LigandRMSDBlockSummaryCSVFile",
                "ScopeLigandPoseRMSDDataFile",
                "ScopeLigandPoseRMSDBlockSummaryCSVFile",
                "ProteinRMSDDataFile",
                "ProteinRMSDBlockSummaryCSVFile",
                "BindingSiteRMSDDataFile",
                "BindingSiteRMSDBlockSummaryCSVFile",
                "ProLIFContactsCSVFile",
                "ProLIFLigNetworkHTML",
                "ContactFrequencySummaryCSVFile",
                "ContactFrequencyBlockSummaryCSVFile",
                "ContactBarcodePlotPNG",
                "ProteinLigandHBondCSVFile",
                "ProteinLigandHBondBlockSummaryCSVFile",
                "ProteinLigandSaltBridgeCSVFile",
                "ProteinLigandWaterBridgeCSVFile",
                "BindingSiteRMSFCSVFile",
                "BindingSiteRMSFBlockSummaryCSVFile",
                "WatpocketCSVFile",
                "LigandRotatableBondDihedralsCSVFile",
                "LigandRotatableBondDihedralDiagramsCSVFile",
            )
        }
        if not any(path is not None for path in paths.values()):
            err_msg = "AnalysisHTMLReport did not receive any supported analysis artifacts."
            self.node_logger.error(err_msg)
            raise ValueError(err_msg)

        # ------------------------------------------------------------- load
        # Every read goes through `amberscope.analysis.load.read_table`, which
        # dispatches on the artifact's declared dialect: the report no longer
        # owns a `.dat` parser and a `.csv` parser that could disagree with the
        # collector's.
        rmsd_series = {
            name: dataframe
            for name, dat_type, _block_type in _RMSD_SERIES
            if (dataframe := _read_artifact_table(paths[dat_type.__name__], dat_type)) is not None
        }
        rmsd_blocks = {
            name: dataframe
            for name, _dat_type, block_type in _RMSD_SERIES
            if (dataframe := _read_artifact_table(paths[block_type.__name__], block_type)) is not None
        }
        interactions = {
            name: _read_artifact_table(paths[artifact_type.__name__], artifact_type)
            for name, artifact_type in _INTERACTION_SERIES
        }
        watpocket_df = _read_artifact_table(paths["WatpocketCSVFile"], WatpocketCSVFile)

        # The frame axis: densified counts are what make a frame with no
        # interaction plot at 0 instead of disappearing from the series.
        # `frame_index` takes dataframes or paths interchangeably, so hand it the
        # RMSD series already parsed above rather than the paths they came from --
        # passing paths would re-read and re-parse whichever file wins.
        axis = frame_index(
            *(rmsd_series.get(name) for name, _dat_type, _block_type in _RMSD_SERIES),
            watpocket_df,
        )
        if axis is None:
            self.node_logger.warning(
                f"{self.id} found no frame-dense source for '{sysname}'. Interaction counts "
                "will be plotted only over frames in which an interaction occurred, so "
                "frames with none will be missing rather than plotted at zero."
            )
        counts = {name: densify_counts(events, name=name, index=axis) for name, events in interactions.items()}

        # -------------------------------------------------------------- draw
        # `"cdn"`, deliberately: the per-system report is written beside its raw
        # CSVs and is normally read with a network available, so it links the
        # library rather than embedding ~3 MB of it in every one of the reports
        # an injected run produces. `ScopeTrialReport` -- one document for a whole
        # run, meant to travel on its own -- uses `BUNDLE_INLINE` instead. The two
        # are not unified on purpose.
        bundle = plot.PlotlyBundle(plot.BUNDLE_CDN)
        cards: list[tuple[str, str, bool]] = [
            ("RMSD", _rmsd_overlay_html(rmsd_series, bundle), False),
            ("RMSD Block Convergence", _block_convergence_html(rmsd_blocks, bundle), False),
            (
                "Binding Site RMSF",
                _rmsf_html(
                    _read_artifact_table(paths["BindingSiteRMSFCSVFile"], BindingSiteRMSFCSVFile),
                    _read_artifact_table(
                        paths["BindingSiteRMSFBlockSummaryCSVFile"], BindingSiteRMSFBlockSummaryCSVFile
                    ),
                    bundle,
                ),
                True,
            ),
            ("Protein-Ligand Interaction Counts", _interaction_counts_html(counts, bundle), True),
            (
                "Contact Occupancy",
                _contact_occupancy_html(
                    _read_artifact_table(paths["ContactFrequencySummaryCSVFile"], ContactFrequencySummaryCSVFile),
                    bundle,
                    top_n=self.top_n_contacts,
                ),
                False,
            ),
            (
                "Contact Occupancy Stability",
                _contact_stability_html(
                    _read_artifact_table(
                        paths["ContactFrequencyBlockSummaryCSVFile"], ContactFrequencyBlockSummaryCSVFile
                    ),
                    bundle,
                    top_n=self.top_n_contacts,
                ),
                False,
            ),
            (
                "Contact Barcode",
                (
                    f'<img src="{_png_to_data_uri(paths["ContactBarcodePlotPNG"])}" '
                    'style="max-width:100%; border:1px solid #ddd; border-radius:8px;" />'
                    if paths["ContactBarcodePlotPNG"] and paths["ContactBarcodePlotPNG"].exists()
                    else _missing_html("Contact barcode PNG not found.")
                ),
                True,
            ),
            ("Hydrogen-Bond Geometry", _hbond_geometry_html(interactions["hbonds"], bundle), False),
            ("WatPocket Water Count", _watpocket_html(watpocket_df, bundle), False),
            (
                "Protein-Ligand Interaction Diagram",
                (
                    _iframe_srcdoc(paths["ProLIFLigNetworkHTML"])
                    if paths["ProLIFLigNetworkHTML"] and paths["ProLIFLigNetworkHTML"].exists()
                    else _missing_html("LigNetwork HTML not found.")
                ),
                True,
            ),
            (
                "Ligand Rotatable-Bond Dihedrals",
                self._torsion_panels_html(
                    _read_artifact_table(
                        paths["LigandRotatableBondDihedralsCSVFile"], LigandRotatableBondDihedralsCSVFile
                    ),
                    _read_artifact_table(
                        paths["LigandRotatableBondDihedralDiagramsCSVFile"],
                        LigandRotatableBondDihedralDiagramsCSVFile,
                    ),
                    bundle,
                ),
                True,
            ),
        ]

        if not bundle.emitted:
            self.node_logger.warning(
                f"{self.id} rendered no plotly figure for '{sysname}': every plotted artifact "
                "was missing or empty. The report will contain only placeholders."
            )

        cards_html = "\n".join(
            f'    <div class="card{" full" if full else ""}">\n'
            f"      <h2>{html.escape(title)}</h2>\n"
            f"      {body}\n"
            "    </div>\n"
            for title, body, full in cards
        )
        out_html.write_text(self._document(sysname, cards_html, self.label), encoding="utf-8")

        self.output_artifacts = self.fill_output_artifacts(sysname, out_html=out_html)
        return self.output_artifacts

    @staticmethod
    def _document(sysname: str, cards_html: str, label: Optional[str] = None) -> str:
        """Wrap the rendered cards in the report shell.

        ``label`` reaches the title because a per-(target, window, ligand) report is
        one of several near-identical files; a reader who opens one directly has
        nothing else to tell them which window and which ligand it describes.
        """
        heading = f"{sysname} ({label})" if label else sysname
        return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>Amberstudio Analysis Report - {html.escape(heading)}</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>
body {{
  font-family: Arial, sans-serif;
  margin: 0;
  background: #f6f8fb;
  color: #1f2937;
}}
.container {{
  max-width: 1400px;
  margin: 0 auto;
  padding: 24px;
}}
h1, h2 {{
  margin: 0 0 12px 0;
}}
p {{
  line-height: 1.5;
}}
.grid {{
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 20px;
}}
.card {{
  background: white;
  border-radius: 12px;
  padding: 18px;
  box-shadow: 0 2px 10px rgba(0,0,0,0.06);
}}
.full {{
  grid-column: 1 / -1;
}}
.torsion-panel {{
  border: 1px solid #e5e7eb;
  border-radius: 10px;
  padding: 16px;
  margin-bottom: 18px;
}}
.torsion-panel h3 {{
  margin: 0 0 10px 0;
  font-size: 18px;
}}
.torsion-diagram {{
  margin-bottom: 12px;
  overflow-x: auto;
}}
.torsion-diagram svg {{
  max-width: 100%;
  height: auto;
}}
.small {{
  color: #6b7280;
  font-size: 14px;
}}
code {{
  background: #eef2f7;
  padding: 2px 6px;
  border-radius: 6px;
}}
</style>
</head>
<body>
<div class="container">
  <h1>Amberstudio Analysis Report</h1>
  <p class="small">System: <code>{html.escape(sysname)}</code></p>
  <p class="small">Per-event specifics stay in the raw CSV artifacts written alongside this report.</p>

  <div class="grid">
{cards_html}  </div>
</div>
</body>
</html>
"""

    def _try_and_skip(self, sysname: str, *, out_html: Path) -> bool:
        if self.skippable:
            try:
                self.output_artifacts = self.fill_output_artifacts(sysname, out_html=out_html)
                self.node_logger.info(f"Skipped {self.id} WorkNode.")
                return True
            except (FileNotFoundError, ValueError) as exc:
                self.node_logger.debug(f"Can't skip {self.id}. Got: {exc}")
        return False

    def fill_output_artifacts(self, sysname: str, *, out_html: Path) -> ArtifactContainer:
        """Wrap the rendered dashboard as this node's declared output.

        Also writes the sidecar ``scope-manifest_{sysname}_{node_id}.json``.  The
        manifest is deliberately **not** returned in the container and not declared in
        ``output_artifact_types``: it is derived, and an on-graph manifest would make
        every fan-in consumer of these nodes unschedulable.

        Raises ``FileNotFoundError`` when the HTML is absent, which is how
        ``_try_and_skip`` decides a previous run cannot be reused.
        """
        if not out_html.exists():
            err_msg = f"Expected AnalysisHTMLReport output not found: {out_html}"
            self.node_logger.error(err_msg)
            raise FileNotFoundError(err_msg)
        return ArtifactContainer(sysname, [AnalysisReportHTML(out_html)])
