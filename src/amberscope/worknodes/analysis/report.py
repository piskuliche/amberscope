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
"""

import base64
import html
import logging
from importlib.util import find_spec
from pathlib import Path
from typing import Any, Optional, Union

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

from amberscope.analysis import densify_counts, frame_index, schema_for
from amberscope.artifacts.analysis import (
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

#: Shared plotly layout so every card looks like part of one dashboard.
#: Passed to ``update_layout`` only -- ``plotly.express`` constructors accept
#: ``template`` but not ``margin``.
_LAYOUT = dict(template="plotly_white", margin=dict(l=55, r=20, t=50, b=45))

#: The three RMSD series, in the order they are drawn on the shared axis.
_RMSD_SERIES: tuple[tuple[str, type, type], ...] = (
    ("ligand", LigandRMSDDataFile, LigandRMSDBlockSummaryCSVFile),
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


class _PlotlyBundle:
    """Hands the plotly.js bundle to whichever figure renders first.

    The bundle used to be hardcoded onto the ligand-RMSD figure.  When that one
    artifact was missing -- a binder leg has no ligand RMSD chain, for instance
    -- *every* plot in the report rendered blank, because no figure carried the
    library.  Whichever card happens to render first now carries it.
    """

    def __init__(self) -> None:
        self._emitted = False

    def take(self) -> Union[str, bool]:
        """Return ``"cdn"`` once, then ``False`` for every subsequent figure."""
        if self._emitted:
            return False
        self._emitted = True
        return "cdn"

    @property
    def emitted(self) -> bool:
        return self._emitted


def _read_artifact_path(input_artifacts: ArtifactContainer, artifact_name: str) -> Optional[Path]:
    """Return a resolved artifact path if the optional artifact is present."""
    try:
        return Path(input_artifacts[artifact_name])
    except KeyError:
        return None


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


def _read_csv(path: Optional[Path]) -> Optional[pd.DataFrame]:
    """Read a CSV that may not exist, returning ``None`` rather than raising."""
    if path is None or not path.exists():
        return None
    try:
        dataframe = pd.read_csv(path)
    except (OSError, ValueError, pd.errors.ParserError):
        return None
    return None if dataframe.empty else dataframe


def _read_dat(path: Optional[Path], value_column: str) -> Optional[pd.DataFrame]:
    """Read a ``frame time_ps value`` series, returning ``None`` rather than raising."""
    if path is None or not path.exists():
        return None
    try:
        dataframe = pd.read_csv(path, comment="#", sep=r"\s+", names=["frame", "time_ps", value_column])
    except (OSError, ValueError, pd.errors.ParserError):
        return None
    return None if dataframe.empty else dataframe


def _axis_title(artifact_type: type, *, default: str) -> str:
    """Return the registry's axis title for an artifact's primary metric."""
    schema = schema_for(artifact_type)
    if schema is None or not schema.metrics:
        return default
    return schema.metrics[0].axis_title


def _label_for(artifact_type: type, *, default: str) -> str:
    """Return the registry's human-readable label for an artifact's metric."""
    schema = schema_for(artifact_type)
    if schema is None or not schema.metrics:
        return default
    return schema.metrics[0].label


def _figure_html(figure: Any, bundle: _PlotlyBundle) -> str:
    return figure.to_html(full_html=False, include_plotlyjs=bundle.take())


# --------------------------------------------------------------------- cards


def _rmsd_overlay_html(series: dict[str, pd.DataFrame], bundle: _PlotlyBundle) -> str:
    """One plot, one trace per RMSD selection, on a shared time axis.

    Replaces three near-identical single-trace cards: the whole point of the
    three RMSDs is to compare them, which three separate y-scales prevent.
    """
    import plotly.graph_objects as go

    if not series:
        return _missing_html("No RMSD series found.")
    figure = go.Figure()
    for name, dataframe in series.items():
        figure.add_trace(go.Scatter(x=dataframe["time_ps"], y=dataframe[name], mode="lines", name=name))
    figure.update_layout(
        title="RMSD",
        xaxis_title="Time (ps)",
        yaxis_title="RMSD (Å)",
        height=380,
        **_LAYOUT,
    )
    return _figure_html(figure, bundle)


def _block_convergence_html(blocks: dict[str, pd.DataFrame], bundle: _PlotlyBundle) -> str:
    """Error-bar plot of per-block means, one trace per metric.

    Replaces three block-summary tables.  ``x`` is the block midpoint in frames,
    ``y`` is ``block_mean``, and the whiskers are the half-width of the
    Student-t interval carried in ``ci_low``/``ci_high``.  A drifting series
    shows up here as a trend across blocks; a converged one does not.
    """
    import plotly.graph_objects as go

    if not blocks:
        return _missing_html("No block summaries found.")
    figure = go.Figure()
    drew = False
    for name, dataframe in blocks.items():
        required = {"block_start_frame", "block_end_frame", "block_mean"}
        if not required.issubset(dataframe.columns):
            continue
        midpoints = 0.5 * (dataframe["block_start_frame"].astype(float) + dataframe["block_end_frame"].astype(float))
        if {"ci_low", "ci_high"}.issubset(dataframe.columns):
            half_width = 0.5 * (dataframe["ci_high"].astype(float) - dataframe["ci_low"].astype(float))
            error_y = dict(type="data", array=half_width.to_numpy(), visible=True)
        else:
            error_y = None
        figure.add_trace(
            go.Scatter(
                x=midpoints,
                y=dataframe["block_mean"].astype(float),
                error_y=error_y,
                mode="markers+lines",
                name=name,
            )
        )
        drew = True
    if not drew:
        return _missing_html("Block summaries carried no per-block columns.")
    figure.update_layout(
        title="Block convergence",
        xaxis_title="Block midpoint (frame)",
        yaxis_title="Block mean (Å)",
        height=380,
        **_LAYOUT,
    )
    return _figure_html(figure, bundle)


def _rmsf_html(
    rmsf: Optional[pd.DataFrame],
    rmsf_blocks: Optional[pd.DataFrame],
    bundle: _PlotlyBundle,
) -> str:
    """Per-residue RMSF bars in sequence order, with block-derived whiskers.

    Ordered by ``resid``, not by magnitude: a bar chart sorted by value
    scrambles the sequence, which is the axis that makes a flexible loop legible
    as a *contiguous region* rather than a set of unrelated tall bars.
    """
    import plotly.graph_objects as go

    if rmsf is None or "rmsf_angstrom" not in rmsf.columns or "resid" not in rmsf.columns:
        return _missing_html("Binding-site RMSF file not found.")

    plot_df = rmsf.sort_values("resid").copy()
    plot_df["residue_label"] = plot_df["resname"].astype(str) + " " + plot_df["resid"].astype(str)

    error_y = None
    if rmsf_blocks is not None and {"resid", "ci_low", "ci_high"}.issubset(rmsf_blocks.columns):
        half_width = (
            rmsf_blocks.assign(_half=0.5 * (rmsf_blocks["ci_high"].astype(float) - rmsf_blocks["ci_low"].astype(float)))
            .groupby("resid", as_index=True)["_half"]
            .first()
        )
        aligned = plot_df["resid"].map(half_width)
        if aligned.notna().any():
            error_y = dict(type="data", array=aligned.fillna(0.0).to_numpy(), visible=True)

    figure = go.Figure(
        go.Bar(
            x=plot_df["residue_label"],
            y=plot_df["rmsf_angstrom"].astype(float),
            error_y=error_y,
            name="RMSF",
        )
    )
    figure.update_layout(
        title=_label_for(BindingSiteRMSFCSVFile, default="Binding-site RMSF"),
        xaxis_title="Residue (sequence order)",
        yaxis_title="RMSF (Å)",
        height=380,
        **_LAYOUT,
    )
    figure.update_xaxes(type="category")
    return _figure_html(figure, bundle)


def _interaction_counts_html(counts: dict[str, pd.DataFrame], bundle: _PlotlyBundle) -> str:
    """The plot issue #7 is really asking for: interaction counts over time.

    Every trace is densified against the trial's frame axis, so a frame with no
    interaction of a given kind plots at ``0`` rather than being skipped.  This
    is the card that replaces "a plot of hbond acceptor id".
    """
    import plotly.graph_objects as go

    drawn = {name: dataframe for name, dataframe in counts.items() if dataframe is not None and not dataframe.empty}
    if not drawn:
        return _missing_html("No protein-ligand interaction tables found.")
    figure = go.Figure()
    for name, dataframe in drawn.items():
        x_col = "time_ps" if "time_ps" in dataframe.columns else "frame"
        figure.add_trace(go.Scatter(x=dataframe[x_col], y=dataframe[name], mode="lines", name=name))
    figure.update_layout(
        title="Protein-ligand interaction counts",
        xaxis_title="Time (ps)",
        yaxis_title="Interactions (count)",
        height=380,
        **_LAYOUT,
    )
    return _figure_html(figure, bundle)


def _contact_occupancy_html(summary: Optional[pd.DataFrame], bundle: _PlotlyBundle, *, top_n: int) -> str:
    """Ranked horizontal bar of contact occupancy."""
    import plotly.express as px

    if summary is None or not {"contact_label", "occupancy_percent"}.issubset(summary.columns):
        return _missing_html("Contact frequency summary file not found.")
    plot_df = summary.head(top_n)
    figure = px.bar(plot_df, x="occupancy_percent", y="contact_label", orientation="h")
    figure.update_layout(
        title="Contact occupancy",
        xaxis_title="Occupancy (%)",
        yaxis_title="Contact",
        height=max(380, 28 * len(plot_df) + 120),
        yaxis={"categoryorder": "total ascending"},
        **_LAYOUT,
    )
    return _figure_html(figure, bundle)


def _contact_stability_html(blocks: Optional[pd.DataFrame], bundle: _PlotlyBundle, *, top_n: int) -> str:
    """Heatmap of per-block contact occupancy: contact x block, colored by mean.

    Replaces the contact block-summary table.  A contact that is present early
    and gone late reads instantly here and not at all in a table of numbers.
    """
    import plotly.express as px

    required = {"contact_label", "block_index", "block_mean"}
    if blocks is None or not required.issubset(blocks.columns):
        return _missing_html("Contact frequency block summary not found.")

    pivot = blocks.pivot_table(
        index="contact_label",
        columns="block_index",
        values="block_mean",
        aggfunc="mean",
    )
    if pivot.empty:
        return _missing_html("Contact frequency block summary carried no blocks.")
    pivot = pivot.loc[pivot.mean(axis=1).sort_values(ascending=False).index[:top_n]]
    figure = px.imshow(
        pivot,
        aspect="auto",
        origin="lower",
        color_continuous_scale="Blues",
        zmin=0.0,
        zmax=1.0,
    )
    figure.update_layout(
        title="Contact occupancy stability",
        xaxis_title="Block index",
        yaxis_title="Contact",
        height=max(380, 24 * len(pivot) + 140),
        coloraxis_colorbar=dict(title="Occupancy"),
        **_LAYOUT,
    )
    return _figure_html(figure, bundle)


def _hbond_geometry_html(hbonds: Optional[pd.DataFrame], bundle: _PlotlyBundle) -> str:
    """2D histogram of H-bond distance against angle.

    This is the per-event "specifics" the deleted 50-row table was gesturing at,
    surfaced as the shape of the distribution instead.  Pooled across all
    donor-acceptor pairs; see the plan's open question about splitting it
    per-interaction.
    """
    import plotly.express as px

    if hbonds is None or not {"distance_angstrom", "angle_deg"}.issubset(hbonds.columns):
        return _missing_html("Protein-ligand hydrogen-bond file not found.")
    figure = px.density_heatmap(
        hbonds,
        x="distance_angstrom",
        y="angle_deg",
        nbinsx=40,
        nbinsy=40,
        color_continuous_scale="Blues",
    )
    figure.update_layout(
        title="Hydrogen-bond geometry",
        xaxis_title="Donor-acceptor distance (Å)",
        yaxis_title="Donor-H-acceptor angle (deg)",
        height=380,
        **_LAYOUT,
    )
    return _figure_html(figure, bundle)


def _watpocket_html(watpocket: Optional[pd.DataFrame], bundle: _PlotlyBundle) -> str:
    """Pocket water count over time -- against ``time_ps`` now that it exists."""
    import plotly.graph_objects as go

    if watpocket is None:
        return _missing_html("WatPocket CSV not found.")
    count_col = next((name for name in _WATPOCKET_COUNT_COLUMNS if name in watpocket.columns), None)
    if count_col is None:
        return _missing_html("WatPocket CSV carried no water-count column.")
    x_col = "time_ps" if "time_ps" in watpocket.columns else "frame"
    figure = go.Figure(go.Scatter(x=watpocket[x_col], y=watpocket[count_col], mode="lines", name="water_count"))
    figure.update_layout(
        title=_label_for(WatpocketCSVFile, default="Pocket water count"),
        xaxis_title="Time (ps)" if x_col == "time_ps" else "Frame",
        yaxis_title=_axis_title(WatpocketCSVFile, default="Water count (count)"),
        height=380,
        **_LAYOUT,
    )
    return _figure_html(figure, bundle)


def _torsion_density_plot_html(
    dataframe: pd.DataFrame,
    *,
    title: str,
    bin_width_deg: float = 5.0,
    bundle: _PlotlyBundle,
) -> str:
    """Render a normalized torsion-density curve over the full dihedral range."""
    import plotly.express as px

    nbins = max(int(np.ceil(360.0 / bin_width_deg)), 1)
    hist, edges = np.histogram(dataframe["angle_deg"], bins=nbins, range=(-180.0, 180.0), density=True)
    centers = 0.5 * (edges[:-1] + edges[1:])
    plot_df = pd.DataFrame({"angle_deg": centers, "density": hist})
    fig = px.line(plot_df, x="angle_deg", y="density", title=title, height=300)
    fig.update_layout(showlegend=False, **_LAYOUT)
    fig.update_xaxes(title_text="Dihedral angle (deg)", range=[-180.0, 180.0])
    fig.update_yaxes(title_text="Normalized density")
    return _figure_html(fig, bundle)


def _torsion_trace_plot_html(
    dataframe: pd.DataFrame,
    *,
    title: str,
    bundle: _PlotlyBundle,
) -> str:
    """Render the torsion angle against time.

    The marginal density alone cannot distinguish "the torsion hopped between
    two rotamers" from "it sat between them"; this trace can.
    """
    import plotly.graph_objects as go

    x_col = "time_ps" if "time_ps" in dataframe.columns else "frame"
    figure = go.Figure(
        go.Scatter(x=dataframe[x_col], y=dataframe["angle_deg"], mode="markers", marker=dict(size=3), name=title)
    )
    figure.update_layout(
        title=title,
        xaxis_title="Time (ps)" if x_col == "time_ps" else "Frame",
        yaxis_title="Dihedral angle (deg)",
        height=300,
        showlegend=False,
        **_LAYOUT,
    )
    figure.update_yaxes(range=[-180.0, 180.0])
    return _figure_html(figure, bundle)


@worknodehelper(
    file_exists=True,
    input_artifact_types=(
        LigandRMSDDataFile,
        LigandRMSDBlockSummaryCSVFile,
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
        bundle: _PlotlyBundle,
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
        rmsd_series = {
            name: dataframe
            for name, dat_type, _block_type in _RMSD_SERIES
            if (dataframe := _read_dat(paths[dat_type.__name__], name)) is not None
        }
        rmsd_blocks = {
            name: dataframe
            for name, _dat_type, block_type in _RMSD_SERIES
            if (dataframe := _read_csv(paths[block_type.__name__])) is not None
        }
        interactions = {name: _read_csv(paths[artifact_type.__name__]) for name, artifact_type in _INTERACTION_SERIES}
        watpocket_df = _read_csv(paths["WatpocketCSVFile"])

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
        bundle = _PlotlyBundle()
        cards: list[tuple[str, str, bool]] = [
            ("RMSD", _rmsd_overlay_html(rmsd_series, bundle), False),
            ("RMSD Block Convergence", _block_convergence_html(rmsd_blocks, bundle), False),
            (
                "Binding Site RMSF",
                _rmsf_html(
                    _read_csv(paths["BindingSiteRMSFCSVFile"]),
                    _read_csv(paths["BindingSiteRMSFBlockSummaryCSVFile"]),
                    bundle,
                ),
                True,
            ),
            ("Protein-Ligand Interaction Counts", _interaction_counts_html(counts, bundle), True),
            (
                "Contact Occupancy",
                _contact_occupancy_html(
                    _read_csv(paths["ContactFrequencySummaryCSVFile"]), bundle, top_n=self.top_n_contacts
                ),
                False,
            ),
            (
                "Contact Occupancy Stability",
                _contact_stability_html(
                    _read_csv(paths["ContactFrequencyBlockSummaryCSVFile"]), bundle, top_n=self.top_n_contacts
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
                    _read_csv(paths["LigandRotatableBondDihedralsCSVFile"]),
                    _read_csv(paths["LigandRotatableBondDihedralDiagramsCSVFile"]),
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
        out_html.write_text(self._document(sysname, cards_html), encoding="utf-8")

        self.output_artifacts = self.fill_output_artifacts(sysname, out_html=out_html)
        return self.output_artifacts

    @staticmethod
    def _document(sysname: str, cards_html: str) -> str:
        """Wrap the rendered cards in the report shell."""
        return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>Amberstudio Analysis Report - {html.escape(sysname)}</title>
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
        if not out_html.exists():
            err_msg = f"Expected AnalysisHTMLReport output not found: {out_html}"
            self.node_logger.error(err_msg)
            raise FileNotFoundError(err_msg)
        return ArtifactContainer(sysname, [AnalysisReportHTML(out_html)])
