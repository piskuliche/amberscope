"""Tests for :mod:`amberscope.analysis.plot`.

The three properties worth defending here, in order of how expensive they are to
lose:

1. **Every artifact that declares a trial metric has a plotter.**  Without this
   guard a new analysis output silently becomes unplottable -- the plot layer
   just never grows an entry for it, and nothing fails.
2. **Axis titles come from ``SCHEMAS``.**  ``report.py`` hardcoded
   ``"Donor-acceptor distance (Å)"`` beside the H-bond card; a literal cannot
   follow a unit change and that drift is the bug being fixed.
3. **The primitives return figures, never HTML.**  A caller who wants their own
   styling has to be able to stop at the figure.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any, Callable

import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from _workspace_harness import require_plotly  # noqa: E402

from amberstudio.artifacts.analysis import (  # noqa: E402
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

from amberscope.analysis import plot  # noqa: E402
from amberscope.analysis.schema import SCHEMAS, schema_for  # noqa: E402
from amberscope.artifacts.analysis import (  # noqa: E402
    AnalysisReportHTML,
    ContactBarcodePlotPNG,
    ContactFrequencyBlockSummaryCSVFile,
    ContactFrequencySummaryCSVFile,
    LigandRotatableBondDihedralsCSVFile,
    ProLIFContactsCSVFile,
    ProLIFLigNetworkHTML,
    ProteinLigandSaltBridgeCSVFile,
    ProteinLigandWaterBridgeCSVFile,
    ScopeLigandPoseRMSDBlockSummaryCSVFile,
    ScopeLigandPoseRMSDDataFile,
    ScopeTrialReportHTML,
    ScopeREMConvergenceCSV,
    ScopeREMDiffusionCSV,
    ScopeREMExchangeAcceptanceCSV,
    ScopeREMExchangeFluxCSV,
    ScopeREMOccupancyCSV,
    ScopeREMReplicaFlowCSV,
    ScopeREMRoundTripCSV,
    ScopeREMTraversalTimeCSV,
    ScopeREMWalkerDriftCSV,
    ScopeTrialStatsCSV,
    ScopeTrialSummaryCSV,
    WatpocketCSVFile,
)

SYSNAME = "sys"


# --------------------------------------------------------------------- fixtures


def _artifact_path(directory: Path, artifact_type: type) -> Path:
    """Return a filename the artifact registry resolves back to ``artifact_type``."""
    prefix = getattr(artifact_type, "prefix")
    suffix = getattr(artifact_type, "suffix")
    return directory / f"{prefix}_{SYSNAME}{suffix}"


def _write_dat(directory: Path, artifact_type: type) -> Path:
    path = _artifact_path(directory, artifact_type)
    path.write_text("# frame time_ps value\n0 0.0 1.00\n1 1.0 1.25\n2 2.0 1.10\n", encoding="utf-8")
    return path


def _write_csv(directory: Path, artifact_type: type, rows: list[dict[str, Any]]) -> Path:
    path = _artifact_path(directory, artifact_type)
    pd.DataFrame(rows).to_csv(path, index=False)
    return path


def _block_summary_rows(label: str) -> list[dict[str, Any]]:
    return [
        {
            "metric": label,
            "block_index": index,
            "block_start_frame": index * 2,
            "block_end_frame": index * 2 + 1,
            "block_n_samples": 2,
            "n_blocks": 2,
            "n_samples_used": 4,
            "confidence_level": 0.95,
            "block_mean": 1.0 + 0.1 * index,
            "mean": 1.05,
            "sd_block_means": 0.07,
            "sem_block_means": 0.05,
            "t_critical": 12.7,
            "ci_low": 0.9 + 0.1 * index,
            "ci_high": 1.1 + 0.1 * index,
        }
        for index in (0, 1)
    ]


def _rmsf_rows() -> list[dict[str, Any]]:
    return [
        {
            "segid": "A",
            "resid": resid,
            "resname": "ALA",
            "atom_name": "CA",
            "atom_index": resid * 3,
            "n_atoms": 5,
            "rmsf_angstrom": 0.5 + 0.1 * resid,
        }
        for resid in (12, 11, 13)  # deliberately out of order: the plotter must sort
    ]


def _contact_rows() -> list[dict[str, Any]]:
    return [
        {
            "ligand": "LIG1",
            "protein": f"ALA{resid}",
            "interaction": "Hydrophobic",
            "atoms": "C1-CB",
            "contact_label": f"ALA{resid}|Hydrophobic",
            "n_frames": 3,
            "occupancy_fraction": 0.5 + 0.1 * index,
            "occupancy_percent": 50.0 + 10.0 * index,
        }
        for index, resid in enumerate((11, 12))
    ]


def _write_prolif_contacts(directory: Path) -> Path:
    """Write the wide four-level ProLIF matrix ``read_table`` parses back."""
    path = _artifact_path(directory, ProLIFContactsCSVFile)
    columns = pd.MultiIndex.from_tuples(
        [
            ("LIG1", "ALA11", "Hydrophobic", "C1-CB"),
            ("LIG1", "ALA12", "HBAcceptor", "O1-N"),
        ],
        names=["ligand", "protein", "interaction", "atoms"],
    )
    frame = pd.DataFrame([[True, False], [True, True], [False, True]], columns=columns)
    frame.index.name = "frame"
    frame.to_csv(path)
    return path


def _write_all(directory: Path) -> dict[type, Path]:
    """Materialize one hand-built fixture per artifact class that has a plotter."""
    paths: dict[type, Path] = {}
    for dat_type in (LigandRMSDDataFile, ScopeLigandPoseRMSDDataFile, ProteinRMSDDataFile, BindingSiteRMSDDataFile):
        paths[dat_type] = _write_dat(directory, dat_type)

    for block_type, label in (
        (LigandRMSDBlockSummaryCSVFile, "ligand-rmsd"),
        (ScopeLigandPoseRMSDBlockSummaryCSVFile, "scope-ligand-pose-rmsd"),
        (ProteinRMSDBlockSummaryCSVFile, "protein-rmsd"),
        (BindingSiteRMSDBlockSummaryCSVFile, "binding-site-rmsd"),
        (ProteinLigandHBondBlockSummaryCSVFile, "protein-ligand-hbonds"),
    ):
        paths[block_type] = _write_csv(directory, block_type, _block_summary_rows(label))

    paths[WatpocketCSVFile] = _write_csv(
        directory,
        WatpocketCSVFile,
        [{"frame": i, "time_ps": float(i), "water_count": 4 - i, "water_resids": "101 102"} for i in range(3)],
    )
    paths[ProteinLigandHBondCSVFile] = _write_csv(
        directory,
        ProteinLigandHBondCSVFile,
        [
            {
                "frame": 0,
                "time_ps": 0.0,
                "distance_angstrom": 2.9,
                "angle_deg": 160.0,
                "donor_index": 10,
                "donor_resid": 11,
                "hydrogen_index": 11,
                "hydrogen_resid": 11,
                "acceptor_index": 40,
                "acceptor_resid": 300,
            },
            {
                "frame": 2,
                "time_ps": 2.0,
                "distance_angstrom": 3.1,
                "angle_deg": 150.0,
                "donor_index": 10,
                "donor_resid": 11,
                "hydrogen_index": 11,
                "hydrogen_resid": 11,
                "acceptor_index": 40,
                "acceptor_resid": 300,
            },
        ],
    )
    paths[ProteinLigandSaltBridgeCSVFile] = _write_csv(
        directory,
        ProteinLigandSaltBridgeCSVFile,
        [
            {
                "frame": 1,
                "time_ps": 1.0,
                "distance_angstrom": 3.4,
                "protein_index": 22,
                "protein_resid": 45,
                "ligand_index": 3,
                "ligand_resid": 300,
            }
        ],
    )
    paths[ProteinLigandWaterBridgeCSVFile] = _write_csv(
        directory,
        ProteinLigandWaterBridgeCSVFile,
        [
            {
                "frame": 1,
                "time_ps": 1.0,
                "ligand_min_distance_angstrom": 3.0,
                "protein_min_distance_angstrom": 3.2,
                "water_index": 900,
                "water_resid": 501,
            }
        ],
    )
    paths[LigandRotatableBondDihedralsCSVFile] = _write_csv(
        directory,
        LigandRotatableBondDihedralsCSVFile,
        [
            {
                "frame": frame,
                "time_ps": float(frame),
                "angle_deg": angle,
                "bond_index": bond,
                "torsion_label": f"t{bond}",
                "bond_label": f"C{bond}-C{bond + 1}",
                "atom1_idx": 1,
                "atom2_idx": 2,
                "atom3_idx": 3,
                "atom4_idx": 4,
            }
            for bond in (0, 1)
            for frame, angle in ((0, -60.0), (1, 60.0), (2, 175.0))
        ],
    )
    paths[ProLIFContactsCSVFile] = _write_prolif_contacts(directory)
    paths[BindingSiteRMSFCSVFile] = _write_csv(directory, BindingSiteRMSFCSVFile, _rmsf_rows())
    paths[BindingSiteRMSFBlockSummaryCSVFile] = _write_csv(
        directory,
        BindingSiteRMSFBlockSummaryCSVFile,
        [
            {
                "segid": "A",
                "resid": resid,
                "resname": "ALA",
                "atom_name": "CA",
                "atom_index": resid * 3,
                "block_index": block,
                "block_start_frame": block * 2,
                "block_end_frame": block * 2 + 1,
                "block_n_samples": 2,
                "block_mean": 0.5 + 0.1 * block,
                "mean": 0.55,
                "sd_block_means": 0.05,
                "sem_block_means": 0.03,
                "ci_low": 0.45,
                "ci_high": 0.65,
            }
            for resid in (11, 12)
            for block in (0, 1)
        ],
    )
    paths[ContactFrequencySummaryCSVFile] = _write_csv(directory, ContactFrequencySummaryCSVFile, _contact_rows())
    paths[ContactFrequencyBlockSummaryCSVFile] = _write_csv(
        directory,
        ContactFrequencyBlockSummaryCSVFile,
        [
            {
                **row,
                "block_index": block,
                "block_start_frame": block * 2,
                "block_end_frame": block * 2 + 1,
                "block_n_samples": 2,
                "n_blocks": 2,
                "n_samples_used": 4,
                "confidence_level": 0.95,
                "block_mean": 0.4 + 0.1 * block,
                "mean": 0.45,
                "sd_block_means": 0.05,
                "sem_block_means": 0.03,
                "ci_low": 0.35,
                "ci_high": 0.55,
            }
            for row in _contact_rows()
            for block in (0, 1)
        ],
    )
    paths[ScopeTrialSummaryCSV] = _write_csv(
        directory,
        ScopeTrialSummaryCSV,
        [
            {
                "env": "complex",
                "trial": "1",
                "stage": "production",
                "lambda": "0.0",
                "metric": metric,
                "frame": frame,
                "time_ps": float(frame),
                "value": 1.0 + 0.1 * frame,
            }
            for metric in ("ligand-rmsd", "protein-ligand-hbonds:count")
            for frame in range(3)
        ],
    )
    paths[ScopeTrialStatsCSV] = _write_csv(
        directory,
        ScopeTrialStatsCSV,
        [
            {
                "env": "complex",
                "trial": "1",
                "stage": "production",
                "lambda": "0.0",
                "metric": metric,
                "n": 3,
                "mean": 1.1,
                "std": 0.1,
                "sem": 0.06,
                "ci_low": 0.98,
                "ci_high": 1.22,
                "trial_spread_std": 0.0,
                "trial_spread_range": 0.0,
            }
            for metric in ("ligand-rmsd", "protein-ligand-hbonds:count")
        ],
    )
    paths.update(_write_rem(directory))
    return paths


def _write_rem(directory: Path) -> dict[type, Path]:
    """Fixtures for the replica-exchange plotters.

    A four-window ladder, which is the smallest size that still has interior windows --
    the drift plot scales its colours off the interior only, so a two-window fixture would
    exercise the fallback rather than the real path.
    """
    windows = (1, 2, 3, 4)
    paths: dict[type, Path] = {}

    paths[ScopeREMDiffusionCSV] = _write_csv(
        directory,
        ScopeREMDiffusionCSV,
        [
            {"exchange": exchange, "start_window": window, "squared_displacement": float((exchange % 3) ** 2)}
            for exchange in range(4)
            for window in windows
        ],
    )
    paths[ScopeREMOccupancyCSV] = _write_csv(
        directory,
        ScopeREMOccupancyCSV,
        [
            {"start_window": start, "window": window, "occupancy_fraction": 0.25}
            for start in windows
            for window in windows
        ],
    )
    paths[ScopeREMExchangeAcceptanceCSV] = _write_csv(
        directory,
        ScopeREMExchangeAcceptanceCSV,
        [
            {"walker": walker, "window": window, "attempts_count": 40, "acceptance_fraction": 0.6}
            for walker in windows
            for window in windows
        ],
    )
    paths[ScopeREMExchangeFluxCSV] = _write_csv(
        directory,
        ScopeREMExchangeFluxCSV,
        [
            {
                "window": window,
                "residence_count": 100,
                # Blank at the reflecting endpoints, exactly as the work node writes them.
                "k_up_per_attempt": "" if window == windows[-1] else 0.3,
                "k_down_per_attempt": "" if window == windows[0] else 0.25,
                "up_crossings_count": 30,
                "down_crossings_count": 30,
                "net_flux_per_attempt": 0.0,
                "gross_flux_per_attempt": 0.6,
            }
            for window in windows
        ],
    )
    paths[ScopeREMReplicaFlowCSV] = _write_csv(
        directory,
        ScopeREMReplicaFlowCSV,
        [
            {
                "window": window,
                "f_up_fraction": 1.0 - (index / (len(windows) - 1)),
                "n_up_count": 50,
                "n_down_count": 50,
                "f_drop_fraction": 0.33,
                "up_current_per_attempt": 0.01,
                "diffusivity": 1.0,
                "optimal_density": 1.0,
            }
            for index, window in enumerate(windows)
        ],
    )
    paths[ScopeREMRoundTripCSV] = _write_csv(
        directory,
        ScopeREMRoundTripCSV,
        [{"window": window, "round_trips_count": 3} for window in windows],
    )
    paths[ScopeREMTraversalTimeCSV] = _write_csv(
        directory,
        ScopeREMTraversalTimeCSV,
        [{"traversal_index": index, "traversal_time_attempt": float(10 + index)} for index in range(6)],
    )
    paths[ScopeREMConvergenceCSV] = _write_csv(
        directory,
        ScopeREMConvergenceCSV,
        [
            {
                "block_index": block,
                "window": window,
                "f_up_fraction": 1.0 - (index / (len(windows) - 1)),
                "round_trips_count": 2,
            }
            for block in (0, 1)
            for index, window in enumerate(windows)
        ],
    )
    paths[ScopeREMWalkerDriftCSV] = _write_csv(
        directory,
        ScopeREMWalkerDriftCSV,
        [
            {
                "walker": walker,
                "window": window,
                "k_up_per_attempt": 0.3,
                "k_down_per_attempt": 0.25,
                "drift_per_attempt": 0.05 * (1 if walker % 2 else -1),
                "residence_count": 100,
            }
            for walker in windows
            for window in windows
        ],
    )
    return paths


@pytest.fixture
def outputs(tmp_path: Path) -> dict[type, Path]:
    require_plotly()
    return _write_all(tmp_path)


def _figures(result: Any) -> list[Any]:
    """Normalize a plotter result to a list of figures."""
    return list(result) if isinstance(result, list) else [result]


def _single(result: Any) -> Any:
    """Assert a plotter returned exactly one figure and hand it back."""
    assert result is not None
    assert not isinstance(result, list)
    return result


def _is_figure(candidate: Any) -> bool:
    import plotly.graph_objects as go

    return isinstance(candidate, go.Figure)


# ------------------------------------------------------------------- coverage


def test_every_schema_that_declares_metrics_has_a_plotter() -> None:
    """A new analysis output must not silently become unplottable.

    ``SCHEMAS`` declaring a metric is the statement "this file reports a
    quantity".  If that statement is made and no plotter exists, the output is
    collected into the trial summary but can never be drawn, and nothing
    anywhere fails.  This guard is the only thing that notices.
    """
    missing = sorted(
        artifact_type.__name__
        for artifact_type, schema in SCHEMAS.items()
        if schema.metrics and plot.plotter_for(artifact_type) is None
    )
    assert not missing, f"SCHEMAS entries declaring metrics with no PLOTTERS entry: {missing}"


def test_plotters_are_a_subset_of_schemas() -> None:
    """A plotter for an artifact with no schema could not resolve its axis titles."""
    undeclared = sorted(artifact_type.__name__ for artifact_type in plot.PLOTTERS if schema_for(artifact_type) is None)
    assert not undeclared, f"PLOTTERS entries with no SCHEMAS entry: {undeclared}"


def test_opaque_artifacts_have_no_plotter() -> None:
    """A PNG, an HTML document and a PDB are not figures."""
    for artifact_type in (
        ContactBarcodePlotPNG,
        ProLIFLigNetworkHTML,
        AnalysisReportHTML,
        ScopeTrialReportHTML,
    ):
        assert artifact_type not in plot.PLOTTERS


# ---------------------------------------------------------------- for_artifact


def test_for_artifact_returns_a_figure_for_every_registered_plotter(outputs: dict[type, Path]) -> None:
    """Every plotter draws something from a hand-built fixture, and only figures."""
    for artifact_type, path in outputs.items():
        result = plot.for_artifact(path)
        assert result is not None, f"{artifact_type.__name__} produced no figure"
        drawn = _figures(result)
        assert drawn, f"{artifact_type.__name__} produced an empty figure list"
        for figure in drawn:
            assert _is_figure(figure), f"{artifact_type.__name__} returned {type(figure)!r}, not a Figure"
            assert not isinstance(figure, str)


def test_for_artifact_covers_every_plotter(outputs: dict[type, Path]) -> None:
    """The fixture set exercises the whole registry, so coverage cannot rot."""
    assert set(outputs) == set(plot.PLOTTERS)


def test_torsions_return_one_panel_pair_per_torsion(outputs: dict[type, Path]) -> None:
    """Dihedrals return a list: a density and an angle-vs-time trace per torsion.

    The marginal density alone cannot distinguish "hopped between two rotamers"
    from "sat between them"; both figures ship for that reason.
    """
    result = plot.for_artifact(outputs[LigandRotatableBondDihedralsCSVFile])
    assert isinstance(result, list)
    assert len(result) == 4  # two torsions in the fixture, two panels each


def test_trial_summary_returns_one_figure_per_metric(outputs: dict[type, Path]) -> None:
    """Collected metrics have different units, so they cannot share a y-axis."""
    result = plot.for_artifact(outputs[ScopeTrialSummaryCSV])
    assert isinstance(result, list)
    assert len(result) == 2


def test_for_artifact_returns_none_for_opaque_artifacts(tmp_path: Path) -> None:
    """An opaque artifact degrades to ``None``, it does not raise."""
    require_plotly()
    for artifact_type, payload in (
        (ContactBarcodePlotPNG, b"\x89PNG\r\n\x1a\n"),
        (ProLIFLigNetworkHTML, b"<html></html>"),
        (AnalysisReportHTML, b"<html></html>"),
    ):
        path = _artifact_path(tmp_path, artifact_type)
        path.write_bytes(payload)
        assert plot.for_artifact(path) is None


def test_for_artifact_returns_none_for_missing_and_empty_inputs(tmp_path: Path) -> None:
    """Missing or empty inputs degrade, matching ``report.py``'s placeholder rule."""
    require_plotly()
    missing = _artifact_path(tmp_path, LigandRMSDDataFile)
    assert plot.for_artifact(missing) is None

    empty = _artifact_path(tmp_path, ProteinLigandHBondCSVFile)
    empty.write_text("", encoding="utf-8")
    assert plot.for_artifact(empty) is None

    unrecognized = tmp_path / "not-an-analysis-output.txt"
    unrecognized.write_text("hello\n", encoding="utf-8")
    assert plot.for_artifact(unrecognized) is None


def test_for_directory_keys_by_artifact_class(outputs: dict[type, Path], tmp_path: Path) -> None:
    """A whole work directory becomes figures keyed by producing class."""
    figures = plot.for_directory(tmp_path)
    assert figures
    assert "LigandRMSDDataFile" in figures
    assert any(key.startswith("LigandRotatableBondDihedralsCSVFile[") for key in figures)
    for figure in figures.values():
        assert _is_figure(figure)


# ----------------------------------------------------------------- axis titles


def test_dat_series_y_axis_title_is_the_declared_metric_axis_title(outputs: dict[type, Path]) -> None:
    """No literal ``"RMSD (Å)"`` leaks in: the metric declares it."""
    schema = schema_for(LigandRMSDDataFile)
    assert schema is not None
    expected = schema.metrics[0].axis_title
    figure = _single(plot.for_artifact(outputs[LigandRMSDDataFile]))
    assert figure.layout.yaxis.title.text == expected
    assert expected == "Ligand RMSD (Å)"  # pins the declaration this test is guarding


def test_time_axis_title_is_the_declared_axis_column(outputs: dict[type, Path]) -> None:
    """``time_ps`` is a ``ROLE_AXIS`` column and titles itself."""
    schema = schema_for(LigandRMSDDataFile)
    assert schema is not None
    column = schema.column("time_ps")
    assert column is not None
    figure = _single(plot.for_artifact(outputs[LigandRMSDDataFile]))
    assert figure.layout.xaxis.title.text == column.axis_title


def test_hbond_geometry_axis_titles_come_from_the_schema(outputs: dict[type, Path]) -> None:
    """The card ``report.py`` hardcoded ``"Donor-acceptor distance (Å)"`` for."""
    schema = schema_for(ProteinLigandHBondCSVFile)
    assert schema is not None
    distance = schema.column("distance_angstrom")
    angle = schema.column("angle_deg")
    assert distance is not None and angle is not None

    figures = _figures(plot.for_artifact(outputs[ProteinLigandHBondCSVFile]))
    geometry = figures[-1]
    assert geometry.layout.xaxis.title.text == distance.axis_title
    assert geometry.layout.yaxis.title.text == angle.axis_title
    # And explicitly not the literal that used to sit beside the card.
    assert geometry.layout.xaxis.title.text != "Donor-acceptor distance (Å)"


def test_hbond_count_axis_title_is_the_declared_metric(outputs: dict[type, Path]) -> None:
    """The densified-count trace is titled by the event table's count metric."""
    schema = schema_for(ProteinLigandHBondCSVFile)
    assert schema is not None
    counts = _figures(plot.for_artifact(outputs[ProteinLigandHBondCSVFile]))[0]
    assert counts.layout.yaxis.title.text == schema.metrics[0].axis_title


def test_contact_occupancy_axis_titles_are_disambiguated_per_artifact(outputs: dict[type, Path]) -> None:
    """``occupancy_percent`` and ``contact_label`` title themselves from SCHEMAS."""
    schema = schema_for(ContactFrequencySummaryCSVFile)
    assert schema is not None
    occupancy = schema.column("occupancy_percent")
    label = schema.column("contact_label")
    assert occupancy is not None and label is not None
    figure = _single(plot.for_artifact(outputs[ContactFrequencySummaryCSVFile]))
    assert figure.layout.xaxis.title.text == occupancy.axis_title
    assert figure.layout.yaxis.title.text == label.axis_title


def test_block_summary_axis_titles_are_artifact_specific(outputs: dict[type, Path]) -> None:
    """``block_mean`` is angstrom for RMSD and fraction for contacts.

    A context-free column-name table cannot answer this, which is why the
    plotter re-titles with the producing artifact's own declaration.
    """
    rmsd_schema = schema_for(LigandRMSDBlockSummaryCSVFile)
    contact_schema = schema_for(ContactFrequencyBlockSummaryCSVFile)
    assert rmsd_schema is not None and contact_schema is not None
    rmsd_column = rmsd_schema.column("block_mean")
    contact_column = contact_schema.column("block_mean")
    assert rmsd_column is not None and contact_column is not None
    assert rmsd_column.axis_title != contact_column.axis_title

    rmsd_figure = _single(plot.for_artifact(outputs[LigandRMSDBlockSummaryCSVFile]))
    assert rmsd_figure.layout.yaxis.title.text == rmsd_column.axis_title


def test_rmsf_bars_are_ordered_by_resid_not_by_magnitude(outputs: dict[type, Path]) -> None:
    """Sorting by value scrambles the sequence axis a flexible loop reads on."""
    figure = _single(plot.for_artifact(outputs[BindingSiteRMSFCSVFile]))
    assert list(figure.data[0].x) == [11, 12, 13]


# ------------------------------------------------------------------ primitives


def test_primitives_return_figures_not_html() -> None:
    """The separation the whole module exists for."""
    require_plotly()
    frame = pd.DataFrame(
        {
            "frame": [0, 1, 2],
            "time_ps": [0.0, 1.0, 2.0],
            "metric": ["ligand-rmsd"] * 3,
            "value": [1.0, 1.2, 1.1],
        }
    )
    primitives: list[Callable[[], Any]] = [
        lambda: plot.timeseries(frame),
        lambda: plot.distribution(frame, "value"),
        lambda: plot.joint_distribution(frame, "time_ps", "value"),
        lambda: plot.bars(frame, x="value", y="metric"),
        lambda: plot.heatmap(frame, index="metric", columns="frame", values="value"),
        lambda: plot.errorbars(frame, x="frame", y="value"),
    ]
    for build in primitives:
        figure = build()
        assert _is_figure(figure)
        assert not isinstance(figure, str)


def test_primitives_degrade_on_missing_and_empty_input() -> None:
    """An absent or empty frame yields an empty figure, never an exception."""
    require_plotly()
    empty = pd.DataFrame()
    for figure in (
        plot.timeseries(None),
        plot.timeseries(empty),
        plot.distribution(None, "value"),
        plot.distribution(empty, "value"),
        plot.joint_distribution(empty, "a", "b"),
        plot.bars(empty, x="a", y="b"),
        plot.heatmap(empty, index="a", columns="b", values="c"),
        plot.errorbars(empty, x="a", y="b"),
        plot.barcode(None),
        plot.barcode(empty),
    ):
        assert _is_figure(figure)
        assert len(figure.data) == 0


def test_bars_rejects_an_unknown_orientation() -> None:
    require_plotly()
    frame = pd.DataFrame({"a": [1.0], "b": ["x"]})
    with pytest.raises(ValueError, match="orientation"):
        plot.bars(frame, x="a", y="b", orientation="diagonal")


def test_barcode_rebuilds_the_matrix_from_the_wide_prolif_table(tmp_path: Path) -> None:
    """``ContactBarcodePlot`` writes only a PNG; the matrix is recomputed here."""
    require_plotly()
    path = _write_prolif_contacts(tmp_path)
    figure = _single(plot.for_artifact(path))
    assert _is_figure(figure)
    assert len(figure.data) == 1
    # Two contacts in the fixture, three frames.
    assert len(figure.data[0].y) == 2
    assert len(figure.data[0].x) == 3


def test_barcode_top_n_keeps_the_most_occupied_contacts(tmp_path: Path) -> None:
    require_plotly()
    from amberscope.analysis import load

    frame = load.read_table(_write_prolif_contacts(tmp_path), ProLIFContactsCSVFile)
    figure = plot.barcode(frame, top_n=1)
    assert len(figure.data[0].y) == 1


def test_distribution_density_normalizes_over_a_fixed_range() -> None:
    """A torsion density spans the full dihedral domain, sampled or not."""
    require_plotly()
    frame = pd.DataFrame({"angle_deg": [-60.0, -59.0, 60.0]})
    figure = plot.distribution(frame, "angle_deg", bins=72, range=(-180.0, 180.0), density=True)
    assert list(figure.layout.xaxis.range) == [-180.0, 180.0]
    assert figure.layout.yaxis.title.text == "Normalized density"


# --------------------------------------------------------------- plotly bundle


@pytest.mark.parametrize("mode", ["cdn", "inline"])
def test_plotly_bundle_emits_exactly_once(mode: str) -> None:
    """Both callers' strategies are preserved; neither is unified away."""
    bundle = plot.PlotlyBundle(mode)
    assert bundle.emitted is False
    assert bundle.take() == mode
    assert bundle.emitted is True
    assert bundle.take() is False
    assert bundle.take() is False


def test_plotly_bundle_rejects_an_unknown_mode() -> None:
    with pytest.raises(ValueError, match="include must be one of"):
        plot.PlotlyBundle("carrier-pigeon")


def test_figure_html_emits_one_cdn_tag_across_a_document() -> None:
    """The per-system report asserts exactly one ``cdn.plot.ly`` tag."""
    require_plotly()
    frame = pd.DataFrame({"frame": [0, 1], "time_ps": [0.0, 1.0], "metric": ["m", "m"], "value": [1.0, 2.0]})
    bundle = plot.PlotlyBundle("cdn")
    document = "".join(plot.figure_html(plot.timeseries(frame), bundle) for _ in range(4))
    assert document.count("cdn.plot.ly") == 1


def test_figure_html_inline_bundle_is_emitted_once() -> None:
    require_plotly()
    frame = pd.DataFrame({"frame": [0, 1], "time_ps": [0.0, 1.0], "metric": ["m", "m"], "value": [1.0, 2.0]})
    bundle = plot.PlotlyBundle("inline")
    fragments = [plot.figure_html(plot.timeseries(frame), bundle) for _ in range(3)]
    # The inline bundle is orders of magnitude larger than a bare figure div.
    assert len(fragments[0]) > 100_000
    assert all(len(fragment) < 100_000 for fragment in fragments[1:])


def test_figure_html_without_a_bundle_is_self_contained() -> None:
    """A standalone fragment links the CDN copy so it works on its own."""
    require_plotly()
    frame = pd.DataFrame({"frame": [0, 1], "time_ps": [0.0, 1.0], "metric": ["m", "m"], "value": [1.0, 2.0]})
    assert "cdn.plot.ly" in plot.figure_html(plot.timeseries(frame))


def test_figure_html_explicit_override_wins_over_the_bundle() -> None:
    require_plotly()
    frame = pd.DataFrame({"frame": [0, 1], "time_ps": [0.0, 1.0], "metric": ["m", "m"], "value": [1.0, 2.0]})
    bundle = plot.PlotlyBundle("cdn")
    fragment = plot.figure_html(plot.timeseries(frame), bundle, include_plotlyjs=False)
    assert "cdn.plot.ly" not in fragment
    assert bundle.emitted is False
