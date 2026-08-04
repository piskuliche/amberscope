import base64
import html
import logging
from importlib.util import find_spec
from pathlib import Path
from typing import Any, Optional
import pandas as pd

import numpy as np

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


def _read_artifact_path(input_artifacts: ArtifactContainer, artifact_name: str) -> Optional[Path]:
    """Return a resolved artifact path if the optional artifact is present."""
    try:
        return Path(input_artifacts[artifact_name])
    except KeyError:
        return None


def _table_to_html(dataframe, *, max_rows: int = 50) -> str:
    """Render a dataframe preview as an HTML table for the analysis report."""
    if len(dataframe) > max_rows:
        preview = dataframe.head(max_rows)
        note = f"<p>Showing first {max_rows} of {len(dataframe)} rows.</p>"
    else:
        preview = dataframe
        note = ""
    return note + preview.to_html(index=False, classes="datatable", border=0)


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


def _rmsd_plot_html(path: Path, y_col_name: str, title: str) -> str:
    """Build a Plotly line plot from a three-column RMSD ``.dat`` file."""
    import plotly.graph_objects as go

    dataframe = pd.read_csv(path, comment="#", sep=r"\s+", names=["frame", "time_ps", y_col_name])
    fig = go.Figure()
    fig.add_trace(go.Scatter(x=dataframe["time_ps"], y=dataframe[y_col_name], mode="lines", name=y_col_name))
    fig.update_layout(
        title=title,
        xaxis_title="Time (ps)",
        yaxis_title=y_col_name.replace("_", " "),
        template="plotly_white",
        height=350,
        margin=dict(l=40, r=20, t=50, b=40),
    )
    return fig.to_html(full_html=False, include_plotlyjs="cdn")


def _bar_plot_html(dataframe, *, x_col: str, y_col: str, title: str, top_n: int = 20) -> str:
    """Build a ranked horizontal bar chart for summary-style report panels."""
    import plotly.express as px

    plot_df = dataframe.head(top_n)
    fig = px.bar(
        plot_df,
        x=y_col,
        y=x_col,
        orientation="h",
        title=title,
        template="plotly_white",
        height=max(350, 28 * len(plot_df) + 120),
    )
    fig.update_layout(
        margin=dict(l=40, r=20, t=50, b=40),
        yaxis={"categoryorder": "total ascending"},
    )
    return fig.to_html(full_html=False, include_plotlyjs=False)


def _line_plot_html(dataframe, *, x_col: str, y_col: str, title: str) -> str:
    """Build a Plotly line chart for a dataframe time series."""
    import plotly.express as px

    fig = px.line(dataframe, x=x_col, y=y_col, title=title, template="plotly_white", height=350)
    fig.update_layout(margin=dict(l=40, r=20, t=50, b=40))
    return fig.to_html(full_html=False, include_plotlyjs=False)


def _frame_time_scaffold(*paths: Optional[Path]):
    """Return the first available frame/time table from known time-series artifacts."""

    for path in paths:
        if path is None or not path.exists():
            continue
        if path.suffix == ".dat":
            dataframe = pd.read_csv(path, comment="#", sep=r"\s+", names=["frame", "time_ps", "_value"])
        elif path.suffix == ".csv":
            dataframe = pd.read_csv(path)
        else:
            continue
        if {"frame", "time_ps"}.issubset(dataframe.columns):
            return dataframe.loc[:, ["frame", "time_ps"]].drop_duplicates().sort_values(["frame", "time_ps"])
    return None


def _count_by_frame(dataframe, *, count_col_name: str, frame_time_scaffold=None):
    """Collapse row-wise event tables into per-frame counts for plotting."""
    if dataframe is None:
        return None
    if dataframe.empty:
        counts = pd.DataFrame(columns=["frame", "time_ps", count_col_name])
    else:
        counts = (
            dataframe.groupby(["frame", "time_ps"], as_index=False)
            .size()
            .rename(columns={"size": count_col_name})
            .sort_values(["frame", "time_ps"])
        )
    if frame_time_scaffold is None:
        return counts
    merged = frame_time_scaffold.merge(counts, on=["frame", "time_ps"], how="left")
    merged[count_col_name] = merged[count_col_name].fillna(0).astype(int)
    return merged.sort_values(["frame", "time_ps"])


def _watpocket_x_col(dataframe) -> str:
    if "time_ps" in dataframe.columns:
        return "time_ps"
    return "frame"


def _torsion_density_plot_html(
    dataframe,
    *,
    title: str,
    bin_width_deg: float = 5.0,
    include_plotlyjs: str | bool = False,
) -> str:
    """Render a normalized torsion-density curve over the full dihedral range."""
    import plotly.express as px

    nbins = max(int(np.ceil(360.0 / bin_width_deg)), 1)
    hist, edges = np.histogram(dataframe["angle_deg"], bins=nbins, range=(-180.0, 180.0), density=True)
    centers = 0.5 * (edges[:-1] + edges[1:])
    plot_df = pd.DataFrame({"angle_deg": centers, "density": hist})
    fig = px.line(
        plot_df,
        x="angle_deg",
        y="density",
        title=title,
        template="plotly_white",
        height=300,
    )
    fig.update_layout(margin=dict(l=40, r=20, t=50, b=40), showlegend=False)
    fig.update_xaxes(title_text="Dihedral angle (deg)", range=[-180.0, 180.0])
    fig.update_yaxes(title_text="Normalized density")
    return fig.to_html(full_html=False, include_plotlyjs=include_plotlyjs)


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
)
class AnalysisHTMLReport(BaseSingleWorkNode):
    def __init__(
        self,
        wnid: str,
        *args,
        max_table_rows: int = 50,
        torsion_bin_width_deg: float = 5.0,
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
        if max_table_rows < 1:
            err_msg = f"max_table_rows must be >= 1. Got: {max_table_rows}"
            node_logger.error(err_msg)
            raise ValueError(err_msg)
        if not 0 < torsion_bin_width_deg <= 360:
            err_msg = f"torsion_bin_width_deg must be within (0, 360]. Got: {torsion_bin_width_deg}"
            node_logger.error(err_msg)
            raise ValueError(err_msg)
        self.max_table_rows = max_table_rows
        self.torsion_bin_width_deg = torsion_bin_width_deg
        self.skippable = False

    def resolve_output_html_name(self, sysname: str) -> str:
        """Return the system-specific report filename."""
        return f"{AnalysisReportHTML.prefix}_{sysname}{AnalysisReportHTML.suffix}"

    def resolve_output_html_path(self, sysname: str) -> Path:
        """Return the system-specific report filename in this work directory."""

        if self.work_dir is None:
            return Path(self.resolve_output_html_name(sysname))
        return self.work_dir / f"{AnalysisReportHTML.prefix}_{sysname}{AnalysisReportHTML.suffix}"

    def _run(
        self,
        *,
        cwd: dirpath_t,
        sysname: str,
        binpath: Optional[filepath_t] = None,
        **kwargs,
    ) -> Any:
        del cwd
        del binpath
        del kwargs

        out_html = self.resolve_output_html_path(sysname)
        if self.skippable and self._try_and_skip(sysname, out_html=out_html):
            return self.output_artifacts  # type: ignore[has-type]

        ligand_rmsd = _read_artifact_path(self.input_artifacts, "LigandRMSDDataFile")
        ligand_rmsd_block = _read_artifact_path(self.input_artifacts, "LigandRMSDBlockSummaryCSVFile")
        protein_rmsd = _read_artifact_path(self.input_artifacts, "ProteinRMSDDataFile")
        protein_rmsd_block = _read_artifact_path(self.input_artifacts, "ProteinRMSDBlockSummaryCSVFile")
        binding_site_rmsd = _read_artifact_path(self.input_artifacts, "BindingSiteRMSDDataFile")
        binding_site_rmsd_block = _read_artifact_path(self.input_artifacts, "BindingSiteRMSDBlockSummaryCSVFile")
        prolif_csv = _read_artifact_path(self.input_artifacts, "ProLIFContactsCSVFile")
        prolif_html = _read_artifact_path(self.input_artifacts, "ProLIFLigNetworkHTML")
        contact_summary = _read_artifact_path(self.input_artifacts, "ContactFrequencySummaryCSVFile")
        contact_summary_block = _read_artifact_path(self.input_artifacts, "ContactFrequencyBlockSummaryCSVFile")
        barcode_png = _read_artifact_path(self.input_artifacts, "ContactBarcodePlotPNG")
        protein_ligand_hbonds = _read_artifact_path(self.input_artifacts, "ProteinLigandHBondCSVFile")
        protein_ligand_hbonds_block = _read_artifact_path(self.input_artifacts, "ProteinLigandHBondBlockSummaryCSVFile")
        protein_ligand_salt_bridges = _read_artifact_path(self.input_artifacts, "ProteinLigandSaltBridgeCSVFile")
        protein_ligand_water_bridges = _read_artifact_path(self.input_artifacts, "ProteinLigandWaterBridgeCSVFile")
        binding_site_rmsf = _read_artifact_path(self.input_artifacts, "BindingSiteRMSFCSVFile")
        binding_site_rmsf_block = _read_artifact_path(self.input_artifacts, "BindingSiteRMSFBlockSummaryCSVFile")
        watpocket_csv = _read_artifact_path(self.input_artifacts, "WatpocketCSVFile")
        ligand_rotatable_dihedrals = _read_artifact_path(self.input_artifacts, "LigandRotatableBondDihedralsCSVFile")
        ligand_rotatable_dihedral_diagrams = _read_artifact_path(
            self.input_artifacts, "LigandRotatableBondDihedralDiagramsCSVFile"
        )

        if not any(
            path is not None
            for path in [
                ligand_rmsd,
                ligand_rmsd_block,
                protein_rmsd,
                protein_rmsd_block,
                binding_site_rmsd,
                binding_site_rmsd_block,
                prolif_csv,
                prolif_html,
                contact_summary,
                contact_summary_block,
                barcode_png,
                protein_ligand_hbonds,
                protein_ligand_hbonds_block,
                protein_ligand_salt_bridges,
                protein_ligand_water_bridges,
                binding_site_rmsf,
                binding_site_rmsf_block,
                watpocket_csv,
                ligand_rotatable_dihedrals,
                ligand_rotatable_dihedral_diagrams,
            ]
        ):
            err_msg = "AnalysisHTMLReport did not receive any supported analysis artifacts."
            self.node_logger.error(err_msg)
            raise ValueError(err_msg)

        contact_summary_df = pd.read_csv(contact_summary) if contact_summary and contact_summary.exists() else None
        contact_summary_block_df = (
            pd.read_csv(contact_summary_block) if contact_summary_block and contact_summary_block.exists() else None
        )
        protein_ligand_hbonds_df = (
            pd.read_csv(protein_ligand_hbonds) if protein_ligand_hbonds and protein_ligand_hbonds.exists() else None
        )
        protein_ligand_hbonds_block_df = (
            pd.read_csv(protein_ligand_hbonds_block)
            if protein_ligand_hbonds_block and protein_ligand_hbonds_block.exists()
            else None
        )
        protein_ligand_salt_bridges_df = (
            pd.read_csv(protein_ligand_salt_bridges)
            if protein_ligand_salt_bridges and protein_ligand_salt_bridges.exists()
            else None
        )
        protein_ligand_water_bridges_df = (
            pd.read_csv(protein_ligand_water_bridges)
            if protein_ligand_water_bridges and protein_ligand_water_bridges.exists()
            else None
        )
        binding_site_rmsf_df = (
            pd.read_csv(binding_site_rmsf) if binding_site_rmsf and binding_site_rmsf.exists() else None
        )
        binding_site_rmsf_block_df = (
            pd.read_csv(binding_site_rmsf_block)
            if binding_site_rmsf_block and binding_site_rmsf_block.exists()
            else None
        )
        watpocket_df = pd.read_csv(watpocket_csv) if watpocket_csv and watpocket_csv.exists() else None
        ligand_rotatable_dihedrals_df = (
            pd.read_csv(ligand_rotatable_dihedrals)
            if ligand_rotatable_dihedrals and ligand_rotatable_dihedrals.exists()
            else None
        )
        ligand_rotatable_dihedral_diagrams_df = (
            pd.read_csv(ligand_rotatable_dihedral_diagrams)
            if ligand_rotatable_dihedral_diagrams and ligand_rotatable_dihedral_diagrams.exists()
            else None
        )
        ligand_rmsd_block_df = (
            pd.read_csv(ligand_rmsd_block) if ligand_rmsd_block and ligand_rmsd_block.exists() else None
        )
        protein_rmsd_block_df = (
            pd.read_csv(protein_rmsd_block) if protein_rmsd_block and protein_rmsd_block.exists() else None
        )
        binding_site_rmsd_block_df = (
            pd.read_csv(binding_site_rmsd_block)
            if binding_site_rmsd_block and binding_site_rmsd_block.exists()
            else None
        )
        prolif_preview_df = pd.read_csv(prolif_csv) if prolif_csv and prolif_csv.exists() else None
        frame_time_scaffold = _frame_time_scaffold(ligand_rmsd, protein_rmsd, binding_site_rmsd)
        hbond_count_df = _count_by_frame(
            protein_ligand_hbonds_df,
            count_col_name="n_hbonds",
            frame_time_scaffold=frame_time_scaffold,
        )
        salt_bridge_count_df = _count_by_frame(
            protein_ligand_salt_bridges_df,
            count_col_name="n_salt_bridges",
            frame_time_scaffold=frame_time_scaffold,
        )
        water_bridge_count_df = _count_by_frame(
            protein_ligand_water_bridges_df,
            count_col_name="n_water_bridges",
            frame_time_scaffold=frame_time_scaffold,
        )

        rmsf_plot_df = None
        if binding_site_rmsf_df is not None:
            rmsf_plot_df = binding_site_rmsf_df.copy()
            rmsf_plot_df["residue_label"] = (
                rmsf_plot_df["resname"].astype(str) + " " + rmsf_plot_df["resid"].astype(str)
            )

        ligand_rmsd_plot = (
            _rmsd_plot_html(ligand_rmsd, "ligand_rmsd_angstrom", "Ligand RMSD")
            if ligand_rmsd and ligand_rmsd.exists()
            else _missing_html("Ligand RMSD file not found.")
        )
        protein_rmsd_plot = (
            _rmsd_plot_html(protein_rmsd, "protein_rmsd_angstrom", "Protein RMSD")
            if protein_rmsd and protein_rmsd.exists()
            else _missing_html("Protein RMSD file not found.")
        )
        binding_site_rmsd_plot = (
            _rmsd_plot_html(binding_site_rmsd, "binding_site_rmsd_angstrom", "Binding-Site RMSD")
            if binding_site_rmsd and binding_site_rmsd.exists()
            else _missing_html("Binding-site RMSD file not found.")
        )
        contact_summary_plot = (
            _bar_plot_html(
                contact_summary_df,
                x_col="contact_label",
                y_col="occupancy_percent",
                title="Top Contact Occupancies",
                top_n=20,
            )
            if contact_summary_df is not None and not contact_summary_df.empty
            else _missing_html("Contact frequency summary file not found.")
        )
        protein_ligand_hbond_plot = (
            _line_plot_html(
                hbond_count_df,
                x_col="time_ps",
                y_col="n_hbonds",
                title="Protein-Ligand Hydrogen Bonds Over Time",
            )
            if hbond_count_df is not None and not hbond_count_df.empty
            else _missing_html("Protein-ligand hydrogen-bond file not found.")
        )
        rmsf_plot = (
            _bar_plot_html(
                rmsf_plot_df,
                x_col="residue_label",
                y_col="rmsf_angstrom",
                title="Binding Site RMSF",
                top_n=50,
            )
            if rmsf_plot_df is not None and not rmsf_plot_df.empty
            else _missing_html("Binding-site RMSF file not found.")
        )
        watpocket_plot = (
            _line_plot_html(
                watpocket_df,
                x_col=_watpocket_x_col(watpocket_df),
                y_col="total_count",
                title="WatPocket Water Count Over Time",
            )
            if watpocket_df is not None and not watpocket_df.empty
            else _missing_html("WatPocket CSV not found.")
        )
        salt_bridge_plot = (
            _line_plot_html(
                salt_bridge_count_df,
                x_col="time_ps",
                y_col="n_salt_bridges",
                title="Protein-Ligand Salt Bridges Over Time",
            )
            if salt_bridge_count_df is not None and not salt_bridge_count_df.empty
            else _missing_html("Protein-ligand salt-bridge file not found.")
        )
        water_bridge_plot = (
            _line_plot_html(
                water_bridge_count_df,
                x_col="time_ps",
                y_col="n_water_bridges",
                title="Protein-Ligand Water Bridges Over Time",
            )
            if water_bridge_count_df is not None and not water_bridge_count_df.empty
            else _missing_html("Protein-ligand water-bridge file not found.")
        )
        contact_summary_table = (
            _table_to_html(contact_summary_df, max_rows=self.max_table_rows)
            if contact_summary_df is not None and not contact_summary_df.empty
            else _missing_html("Contact frequency summary file not found.")
        )
        ligand_rmsd_block_table = (
            _table_to_html(ligand_rmsd_block_df, max_rows=self.max_table_rows)
            if ligand_rmsd_block_df is not None and not ligand_rmsd_block_df.empty
            else _missing_html("Ligand RMSD block summary not found.")
        )
        protein_rmsd_block_table = (
            _table_to_html(protein_rmsd_block_df, max_rows=self.max_table_rows)
            if protein_rmsd_block_df is not None and not protein_rmsd_block_df.empty
            else _missing_html("Protein RMSD block summary not found.")
        )
        binding_site_rmsd_block_table = (
            _table_to_html(binding_site_rmsd_block_df, max_rows=self.max_table_rows)
            if binding_site_rmsd_block_df is not None and not binding_site_rmsd_block_df.empty
            else _missing_html("Binding-site RMSD block summary not found.")
        )
        watpocket_table = (
            _table_to_html(watpocket_df, max_rows=self.max_table_rows)
            if watpocket_df is not None and not watpocket_df.empty
            else _missing_html("WatPocket CSV not found.")
        )
        protein_ligand_hbond_block_table = (
            _table_to_html(protein_ligand_hbonds_block_df, max_rows=self.max_table_rows)
            if protein_ligand_hbonds_block_df is not None and not protein_ligand_hbonds_block_df.empty
            else _missing_html("Protein-ligand hydrogen-bond block summary not found.")
        )
        binding_site_rmsf_block_table = (
            _table_to_html(binding_site_rmsf_block_df, max_rows=self.max_table_rows)
            if binding_site_rmsf_block_df is not None and not binding_site_rmsf_block_df.empty
            else _missing_html("Binding-site RMSF block summary not found.")
        )
        contact_summary_block_table = (
            _table_to_html(contact_summary_block_df, max_rows=self.max_table_rows)
            if contact_summary_block_df is not None and not contact_summary_block_df.empty
            else _missing_html("Contact frequency block summary not found.")
        )
        protein_ligand_hbond_table = (
            _table_to_html(protein_ligand_hbonds_df, max_rows=self.max_table_rows)
            if protein_ligand_hbonds_df is not None and not protein_ligand_hbonds_df.empty
            else _missing_html("Protein-ligand hydrogen-bond CSV not found.")
        )
        protein_ligand_salt_bridge_table = (
            _table_to_html(protein_ligand_salt_bridges_df, max_rows=self.max_table_rows)
            if protein_ligand_salt_bridges_df is not None and not protein_ligand_salt_bridges_df.empty
            else _missing_html("Protein-ligand salt-bridge CSV not found.")
        )
        protein_ligand_water_bridge_table = (
            _table_to_html(protein_ligand_water_bridges_df, max_rows=self.max_table_rows)
            if protein_ligand_water_bridges_df is not None and not protein_ligand_water_bridges_df.empty
            else _missing_html("Protein-ligand water-bridge CSV not found.")
        )
        prolif_table = (
            _table_to_html(prolif_preview_df, max_rows=self.max_table_rows)
            if prolif_preview_df is not None and not prolif_preview_df.empty
            else _missing_html("ProLIF contacts CSV not found.")
        )
        ligand_rotatable_dihedral_table = (
            _table_to_html(ligand_rotatable_dihedrals_df, max_rows=self.max_table_rows)
            if ligand_rotatable_dihedrals_df is not None and not ligand_rotatable_dihedrals_df.empty
            else _missing_html("Ligand rotatable-bond dihedral CSV not found.")
        )
        ligand_rotatable_dihedral_panels = _missing_html("Ligand rotatable-bond dihedral outputs not found.")
        if (
            ligand_rotatable_dihedrals_df is not None
            and not ligand_rotatable_dihedrals_df.empty
            and ligand_rotatable_dihedral_diagrams_df is not None
            and not ligand_rotatable_dihedral_diagrams_df.empty
        ):
            diagram_lookup = {
                row["torsion_label"]: row["svg"]
                for _, row in ligand_rotatable_dihedral_diagrams_df.drop_duplicates("torsion_label").iterrows()
            }
            panel_html: list[str] = []
            torsion_labels = list(dict.fromkeys(ligand_rotatable_dihedrals_df["torsion_label"].tolist()))
            for panel_index, torsion_label in enumerate(torsion_labels):
                torsion_df = ligand_rotatable_dihedrals_df.loc[
                    ligand_rotatable_dihedrals_df["torsion_label"] == torsion_label
                ].copy()
                bond_label = torsion_df["bond_label"].iloc[0] if "bond_label" in torsion_df.columns else torsion_label
                svg_html = diagram_lookup.get(torsion_label, "<p>Diagram not available.</p>")
                plot_html = _torsion_density_plot_html(
                    torsion_df,
                    title=f"{torsion_label} ({bond_label})",
                    bin_width_deg=self.torsion_bin_width_deg,
                    include_plotlyjs="cdn" if panel_index == 0 else False,
                )
                panel_html.append(
                    f"""
                    <div class="torsion-panel">
                      <h3>{html.escape(torsion_label)}</h3>
                      <div class="torsion-diagram">{svg_html}</div>
                      <div class="torsion-plot">{plot_html}</div>
                    </div>
                    """
                )
            ligand_rotatable_dihedral_panels = "".join(panel_html)
        barcode_html = (
            f'<img src="{_png_to_data_uri(barcode_png)}" '
            'style="max-width:100%; border:1px solid #ddd; border-radius:8px;" />'
            if barcode_png and barcode_png.exists()
            else _missing_html("Contact barcode PNG not found.")
        )
        ligand_network_html = (
            _iframe_srcdoc(prolif_html)
            if prolif_html and prolif_html.exists()
            else _missing_html("LigNetwork HTML not found.")
        )

        report = f"""<!DOCTYPE html>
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
.datatable {{
  width: 100%;
  border-collapse: collapse;
  font-size: 14px;
}}
.datatable th, .datatable td {{
  border-bottom: 1px solid #e5e7eb;
  padding: 8px 10px;
  text-align: left;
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

  <div class="grid">
    <div class="card">
      <h2>Ligand RMSD</h2>
      {ligand_rmsd_plot}
    </div>

    <div class="card">
      <h2>Protein RMSD</h2>
      {protein_rmsd_plot}
    </div>

    <div class="card">
      <h2>Binding-Site RMSD</h2>
      {binding_site_rmsd_plot}
    </div>

    <div class="card full">
      <h2>Ligand RMSD Block Summary</h2>
      {ligand_rmsd_block_table}
    </div>

    <div class="card full">
      <h2>Protein RMSD Block Summary</h2>
      {protein_rmsd_block_table}
    </div>

    <div class="card full">
      <h2>Binding-Site RMSD Block Summary</h2>
      {binding_site_rmsd_block_table}
    </div>

    <div class="card full">
      <h2>Protein-Ligand Interaction Diagram</h2>
      {ligand_network_html}
    </div>

    <div class="card full">
      <h2>Ligand Rotatable-Bond Dihedral Histograms</h2>
      {ligand_rotatable_dihedral_panels}
    </div>

    <div class="card">
      <h2>Top Contact Occupancies</h2>
      {contact_summary_plot}
    </div>

    <div class="card">
      <h2>Contact Barcode</h2>
      {barcode_html}
    </div>

    <div class="card full">
      <h2>Protein-Ligand Hydrogen Bonds</h2>
      {protein_ligand_hbond_plot}
    </div>

    <div class="card">
      <h2>Protein-Ligand Salt Bridges</h2>
      {salt_bridge_plot}
    </div>

    <div class="card">
      <h2>Protein-Ligand Water Bridges</h2>
      {water_bridge_plot}
    </div>

    <div class="card full">
      <h2>Contact Frequency Summary Table</h2>
      {contact_summary_table}
    </div>

    <div class="card full">
      <h2>Contact Frequency Block Summary</h2>
      {contact_summary_block_table}
    </div>

    <div class="card">
      <h2>Binding Site RMSF</h2>
      {rmsf_plot}
    </div>

    <div class="card">
      <h2>WatPocket Water Count</h2>
      {watpocket_plot}
    </div>

    <div class="card full">
      <h2>WatPocket Table</h2>
      {watpocket_table}
    </div>

    <div class="card full">
      <h2>Protein-Ligand Hydrogen-Bond Table</h2>
      {protein_ligand_hbond_table}
    </div>

    <div class="card full">
      <h2>Protein-Ligand Salt-Bridge Table</h2>
      {protein_ligand_salt_bridge_table}
    </div>

    <div class="card full">
      <h2>Protein-Ligand Water-Bridge Table</h2>
      {protein_ligand_water_bridge_table}
    </div>

    <div class="card full">
      <h2>Protein-Ligand Hydrogen-Bond Block Summary</h2>
      {protein_ligand_hbond_block_table}
    </div>

    <div class="card full">
      <h2>Binding Site RMSF Block Summary</h2>
      {binding_site_rmsf_block_table}
    </div>

    <div class="card full">
      <h2>Ligand Rotatable-Bond Dihedral Table</h2>
      {ligand_rotatable_dihedral_table}
    </div>

    <div class="card full">
      <h2>Raw ProLIF Contact Table</h2>
      <p class="small">Multi-index CSV preview may look flattened by pandas.</p>
      {prolif_table}
    </div>
  </div>
</div>
</body>
</html>
"""
        out_html.write_text(report, encoding="utf-8")

        self.output_artifacts = self.fill_output_artifacts(sysname, out_html=out_html)
        return self.output_artifacts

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
