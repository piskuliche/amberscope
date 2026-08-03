"""Unit tests for ``ScopeTrialCollector`` over synthetic analysis outputs."""

from __future__ import annotations

import csv
from pathlib import Path

import pytest

from amberstudio.artifacts import ArtifactContainer
from amberstudio.artifacts.analysis import (
    LigandRMSDBlockSummaryCSVFile,
    LigandRMSDDataFile,
    ProteinLigandHBondCSVFile,
    ProteinRMSDDataFile,
)
from amberstudio.artifacts.baseartifact import SystemArtifacts
from amberstudio.primitives import WorkNodeRunningError

from amberscope.artifacts.analysis import ScopeTrialStatsCSV, ScopeTrialSummaryCSV
from amberscope.worknodes import ScopeTrialCollector
from amberscope.worknodes.trialcollect import STATS_HEADER, SUMMARY_HEADER


def _write_rmsd_dat(directory: Path, prefix: str, values: list[float]) -> Path:
    path = directory / f"{prefix}_sys.dat"
    lines = ["# frame time_ps value"]
    lines += [f"{frame} {frame * 10.0:.1f} {value:.6f}" for frame, value in enumerate(values)]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def _write_hbond_csv(directory: Path, rows: list[tuple[int, float, str]]) -> Path:
    path = directory / f"{ProteinLigandHBondCSVFile.prefix}_sys.csv"
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(["frame", "time_ps", "donor"])
        writer.writerows(rows)
    return path


def _read_csv(path: Path) -> tuple[list[str], list[list[str]]]:
    with path.open(newline="", encoding="utf-8") as handle:
        rows = list(csv.reader(handle))
    return rows[0], rows[1:]


@pytest.fixture
def two_trial_inputs(tmp_path: Path) -> tuple[SystemArtifacts, dict[str, dict[str, object]]]:
    t1_dir = tmp_path / "t1"
    t2_dir = tmp_path / "t2"
    t1_dir.mkdir()
    t2_dir.mkdir()

    t1_ligand = _write_rmsd_dat(t1_dir, LigandRMSDDataFile.prefix, [1.0, 2.0, 3.0])
    t2_ligand = _write_rmsd_dat(t2_dir, LigandRMSDDataFile.prefix, [4.0, 5.0, 6.0])

    system_artifacts = SystemArtifacts(
        _id="sys",
        data={
            "scope_ligand_rmsd_t1_complex_abfe_last": ArtifactContainer("sys", [LigandRMSDDataFile(t1_ligand)]),
            "scope_ligand_rmsd_t2_complex_abfe_last": ArtifactContainer("sys", [LigandRMSDDataFile(t2_ligand)]),
        },
    )
    provenance: dict[str, dict[str, object]] = {
        "scope_ligand_rmsd_t1_complex_abfe_last": {
            "env": "complex",
            "trial": 1,
            "stage": "vdw",
            "lambda": "1.00000",
        },
        "scope_ligand_rmsd_t2_complex_abfe_last": {
            "env": "complex",
            "trial": 2,
            "stage": "vdw",
            "lambda": "1.00000",
        },
    }
    return system_artifacts, provenance


def test_collector_emits_long_format_rows(tmp_path: Path, two_trial_inputs) -> None:
    system_artifacts, provenance = two_trial_inputs
    node = ScopeTrialCollector(wnid="scope_trial_collect", provenance=provenance)

    result = node.run(system_artifacts, cwd=tmp_path, sysname="sys")

    summary = result[ScopeTrialSummaryCSV.__name__]
    assert isinstance(summary, ScopeTrialSummaryCSV)
    header, rows = _read_csv(Path(summary.filepath))
    assert header == list(SUMMARY_HEADER)
    assert len(rows) == 6

    assert rows[0] == ["complex", "1", "vdw", "1.00000", LigandRMSDDataFile.prefix, "0", "0.0", "1.000000"]
    assert rows[3] == ["complex", "2", "vdw", "1.00000", LigandRMSDDataFile.prefix, "0", "0.0", "4.000000"]
    assert {row[1] for row in rows} == {"1", "2"}
    assert {row[4] for row in rows} == {LigandRMSDDataFile.prefix}


def test_collector_emits_stats_with_trial_spread(tmp_path: Path, two_trial_inputs) -> None:
    system_artifacts, provenance = two_trial_inputs
    node = ScopeTrialCollector(wnid="scope_trial_collect", provenance=provenance)

    result = node.run(system_artifacts, cwd=tmp_path, sysname="sys")

    stats = result[ScopeTrialStatsCSV.__name__]
    assert isinstance(stats, ScopeTrialStatsCSV)
    header, rows = _read_csv(Path(stats.filepath))
    assert header == list(STATS_HEADER)
    assert len(rows) == 2

    by_trial = {row[1]: row for row in rows}
    assert by_trial["1"][5] == "3"  # n
    assert float(by_trial["1"][6]) == pytest.approx(2.0)  # mean of 1, 2, 3
    assert float(by_trial["2"][6]) == pytest.approx(5.0)  # mean of 4, 5, 6
    assert float(by_trial["1"][7]) == pytest.approx(1.0)  # sample std
    assert float(by_trial["1"][9]) < 2.0 < float(by_trial["1"][10])  # ci brackets the mean

    # Trial-to-trial spread of the per-trial means (2.0 and 5.0).
    assert float(by_trial["1"][12]) == pytest.approx(3.0)  # range
    assert float(by_trial["2"][12]) == pytest.approx(3.0)
    assert float(by_trial["1"][11]) == pytest.approx(float(by_trial["2"][11]))


def test_collector_falls_back_to_the_wnid_regex_without_provenance(tmp_path: Path) -> None:
    directory = tmp_path / "run"
    directory.mkdir()
    dat = _write_rmsd_dat(directory, ProteinRMSDDataFile.prefix, [1.0, 2.0])
    system_artifacts = SystemArtifacts(
        _id="sys",
        data={"t7_binder_abfe": ArtifactContainer("sys", [ProteinRMSDDataFile(dat)])},
    )

    node = ScopeTrialCollector(wnid="scope_trial_collect")
    result = node.run(system_artifacts, cwd=tmp_path, sysname="sys")

    _header, rows = _read_csv(Path(result[ScopeTrialSummaryCSV.__name__].filepath))
    assert all(row[0] == "binder" and row[1] == "7" for row in rows)
    assert all(row[2] == "" and row[3] == "" for row in rows)


def test_collector_counts_event_table_rows_per_frame(tmp_path: Path) -> None:
    directory = tmp_path / "run"
    directory.mkdir()
    csv_path = _write_hbond_csv(
        directory,
        [(0, 0.0, "ASP12"), (0, 0.0, "SER44"), (1, 10.0, "ASP12")],
    )
    system_artifacts = SystemArtifacts(
        _id="sys",
        data={"scope_hbonds_t1_complex_abfe_last": ArtifactContainer("sys", [ProteinLigandHBondCSVFile(csv_path)])},
    )
    node = ScopeTrialCollector(
        wnid="scope_trial_collect",
        provenance={"scope_hbonds_t1_complex_abfe_last": {"env": "complex", "trial": 1, "stage": "", "lambda": ""}},
    )

    result = node.run(system_artifacts, cwd=tmp_path, sysname="sys")
    _header, rows = _read_csv(Path(result[ScopeTrialSummaryCSV.__name__].filepath))

    metric = f"{ProteinLigandHBondCSVFile.prefix}:count"
    assert [row[4] for row in rows] == [metric, metric]
    assert [row[7] for row in rows] == ["2.000000", "1.000000"]


def test_collector_raises_when_nothing_is_aggregatable(tmp_path: Path) -> None:
    directory = tmp_path / "run"
    directory.mkdir()
    path = directory / f"{ProteinLigandHBondCSVFile.prefix}_sys.csv"
    path.write_text("donor,acceptor\nASP12,LIG\n", encoding="utf-8")
    system_artifacts = SystemArtifacts(
        _id="sys",
        data={"scope_hbonds_t1_complex_abfe_last": ArtifactContainer("sys", [ProteinLigandHBondCSVFile(path)])},
    )

    node = ScopeTrialCollector(wnid="scope_trial_collect")
    with pytest.raises(WorkNodeRunningError, match="no observations"):
        node.run(system_artifacts, cwd=tmp_path, sysname="sys")


def test_collector_skips_frameless_block_summary_csv_alongside_a_per_frame_series(tmp_path: Path) -> None:
    """A block-summary CSV (no ``frame``/``time_ps`` columns) must be silently
    skipped -- and logged -- while a co-located per-frame ``.dat`` series from
    the same trial still contributes its rows. This is the "frame-less-CSV
    skip path" the collector's docstring promises for block summaries and
    contact-frequency tables."""
    directory = tmp_path / "run"
    directory.mkdir()
    dat_path = _write_rmsd_dat(directory, LigandRMSDDataFile.prefix, [1.0, 2.0])

    block_path = directory / f"{LigandRMSDBlockSummaryCSVFile.prefix}_sys.csv"
    with block_path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(["block_index", "block_mean", "ci_low", "ci_high"])
        writer.writerow(["0", "1.500000", "1.0", "2.0"])

    system_artifacts = SystemArtifacts(
        _id="sys",
        data={
            "scope_ligand_rmsd_t1_complex_abfe_last": ArtifactContainer(
                "sys",
                [LigandRMSDDataFile(dat_path), LigandRMSDBlockSummaryCSVFile(block_path)],
            ),
        },
    )
    provenance = {
        "scope_ligand_rmsd_t1_complex_abfe_last": {"env": "complex", "trial": 1, "stage": "vdw", "lambda": "1.00000"},
    }
    node = ScopeTrialCollector(wnid="scope_trial_collect", provenance=provenance)

    result = node.run(system_artifacts, cwd=tmp_path, sysname="sys")

    _header, rows = _read_csv(Path(result[ScopeTrialSummaryCSV.__name__].filepath))
    # Only the two per-frame observations from the .dat series; the block
    # summary contributed nothing (no crash, no "ligand-rmsd-block-summary"
    # metric in the output).
    assert len(rows) == 2
    assert {row[4] for row in rows} == {LigandRMSDDataFile.prefix}


def test_collector_rejects_a_bad_confidence_level() -> None:
    with pytest.raises(ValueError, match="confidence_level"):
        ScopeTrialCollector(wnid="scope_trial_collect", confidence_level=1.5)


def test_collector_takes_multiple_artifacts_and_nodes() -> None:
    node = ScopeTrialCollector(wnid="scope_trial_collect")
    assert node.takes_multiple_artifacts is True
    assert node.takes_multiple_nodes is True
