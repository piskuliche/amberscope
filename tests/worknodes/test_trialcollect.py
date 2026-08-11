"""Unit tests for ``ScopeTrialCollector`` over synthetic analysis outputs."""

from __future__ import annotations

import csv
import logging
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

from amberscope.analysis import manifest_name, read_manifest
from amberscope.artifacts.analysis import (
    LigandRotatableBondDihedralsCSVFile,
    ScopeTrialStatsCSV,
    ScopeTrialSummaryCSV,
    WatpocketCSVFile,
)
from amberscope.worknodes import ScopeTrialCollector
from amberscope.worknodes.trialcollect import STATS_HEADER, SUMMARY_HEADER
from amberscope.worknodes.watpocket import WATPOCKET_CSV_HEADER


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


def test_collector_ignores_a_block_summary_csv_alongside_a_per_frame_series(tmp_path: Path) -> None:
    """A block-summary CSV contributes nothing while a co-located per-frame
    ``.dat`` series from the same trial still contributes its rows.

    Block summaries are declared as ``ROW_SCOPE_REDUCTION`` and are no longer in
    ``_CSV_TYPES`` at all, so they are filtered out before the collector sees
    them. Either way the contract is the same: no crash, and no
    ``ligand-rmsd-block-summary`` metric in the output."""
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


def _write_full_hbond_csv(directory: Path, rows: list[dict[str, object]]) -> Path:
    """Write an H-bond CSV with the real header, identifiers and magnitudes included."""
    path = directory / f"{ProteinLigandHBondCSVFile.prefix}_sys.csv"
    header = [
        "frame",
        "time_ps",
        "donor_index",
        "donor_resid",
        "hydrogen_index",
        "acceptor_index",
        "acceptor_resid",
        "distance_angstrom",
        "angle_deg",
    ]
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=header)
        writer.writeheader()
        for row in rows:
            writer.writerow({name: row.get(name, 0) for name in header})
    return path


def _hbond_event(frame: int, time_ps: float, acceptor_resid: int) -> dict[str, object]:
    return {
        "frame": frame,
        "time_ps": time_ps,
        "donor_index": 100 + acceptor_resid,
        "donor_resid": acceptor_resid,
        "hydrogen_index": 200 + acceptor_resid,
        "acceptor_index": 300 + acceptor_resid,
        "acceptor_resid": acceptor_resid,
        "distance_angstrom": 2.9,
        "angle_deg": 160.0,
    }


def test_collector_emits_only_the_declared_count_metric_from_an_event_table(tmp_path: Path) -> None:
    """Identifier columns must never become metrics.

    ``donor_index``/``acceptor_resid`` all parse as floats, and the old
    every-numeric-column extraction turned each into a plotted, averaged
    pseudo-observable -- the literal symptom issue #7 reported. Only
    ``<prefix>:count`` may come out of an event table, and it is one row per
    *frame*, not per event.
    """
    directory = tmp_path / "run"
    directory.mkdir()
    dat_path = _write_rmsd_dat(directory, LigandRMSDDataFile.prefix, [1.0, 1.1, 1.2])
    csv_path = _write_full_hbond_csv(
        directory,
        [_hbond_event(0, 0.0, 12), _hbond_event(0, 0.0, 44), _hbond_event(1, 10.0, 12)],
    )
    system_artifacts = SystemArtifacts(
        _id="sys",
        data={
            "scope_ligand_rmsd_t1_complex_abfe_last": ArtifactContainer("sys", [LigandRMSDDataFile(dat_path)]),
            "scope_hbonds_t1_complex_abfe_last": ArtifactContainer("sys", [ProteinLigandHBondCSVFile(csv_path)]),
        },
    )
    key = {"env": "complex", "trial": 1, "stage": "", "lambda": ""}
    node = ScopeTrialCollector(
        wnid="scope_trial_collect",
        provenance={
            "scope_ligand_rmsd_t1_complex_abfe_last": key,
            "scope_hbonds_t1_complex_abfe_last": key,
        },
    )

    result = node.run(system_artifacts, cwd=tmp_path, sysname="sys")
    _header, rows = _read_csv(Path(result[ScopeTrialSummaryCSV.__name__].filepath))

    count_metric = f"{ProteinLigandHBondCSVFile.prefix}:count"
    assert {row[4] for row in rows} == {LigandRMSDDataFile.prefix, count_metric}

    hbond_rows = [row for row in rows if row[4] == count_metric]
    # One row per frame of the trial's axis (3), not one per event (3 events in 2 frames).
    assert len(hbond_rows) == 3
    assert [row[7] for row in hbond_rows] == ["2.000000", "1.000000", "0.000000"]


def test_collector_never_emits_magnitudes_as_trial_metrics(tmp_path: Path) -> None:
    """``distance_angstrom``/``angle_deg`` are undefined on a frame with no event.

    Averaging them answers "mean H-bond distance *given an H-bond exists*",
    which is not the quantity the column name suggests. They stay in the raw CSV
    and appear only as report detail panels.
    """
    directory = tmp_path / "run"
    directory.mkdir()
    csv_path = _write_full_hbond_csv(directory, [_hbond_event(0, 0.0, 12)])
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
    metrics = {row[4] for row in rows}

    for forbidden in ("distance_angstrom", "angle_deg", "acceptor_index", "donor_resid"):
        assert not any(forbidden in metric for metric in metrics), forbidden


def test_collector_densifies_zero_event_frames_into_the_mean(tmp_path: Path) -> None:
    """The regression test for the whole change.

    An event table only carries rows for frames in which an event occurred. Ten
    frames of trajectory with H-bonds in only two of them must average over
    **ten** frames, not two: the eight empty frames contribute ``0``. Without
    the zero-fill the reported mean is ``3/2 = 1.5`` instead of ``3/10 = 0.3``,
    a 5x over-estimate of the H-bond count.

    The mean is asserted numerically on purpose, so a future refactor that drops
    the frame scaffold fails loudly rather than quietly re-inflating the number.
    """
    directory = tmp_path / "run"
    directory.mkdir()
    dat_path = _write_rmsd_dat(directory, LigandRMSDDataFile.prefix, [1.0] * 10)
    csv_path = _write_full_hbond_csv(
        directory,
        [_hbond_event(2, 20.0, 12), _hbond_event(2, 20.0, 44), _hbond_event(5, 50.0, 12)],
    )
    key = {"env": "complex", "trial": 1, "stage": "", "lambda": ""}
    system_artifacts = SystemArtifacts(
        _id="sys",
        data={
            "scope_ligand_rmsd_t1_complex_abfe_last": ArtifactContainer("sys", [LigandRMSDDataFile(dat_path)]),
            "scope_hbonds_t1_complex_abfe_last": ArtifactContainer("sys", [ProteinLigandHBondCSVFile(csv_path)]),
        },
    )
    node = ScopeTrialCollector(
        wnid="scope_trial_collect",
        provenance={
            "scope_ligand_rmsd_t1_complex_abfe_last": key,
            "scope_hbonds_t1_complex_abfe_last": key,
        },
    )

    result = node.run(system_artifacts, cwd=tmp_path, sysname="sys")

    count_metric = f"{ProteinLigandHBondCSVFile.prefix}:count"
    _header, summary_rows = _read_csv(Path(result[ScopeTrialSummaryCSV.__name__].filepath))
    hbond_rows = [row for row in summary_rows if row[4] == count_metric]
    assert len(hbond_rows) == 10
    assert sum(1 for row in hbond_rows if float(row[7]) == 0.0) == 8

    _stats_header, stats_rows = _read_csv(Path(result[ScopeTrialStatsCSV.__name__].filepath))
    hbond_stats = next(row for row in stats_rows if row[4] == count_metric)
    assert hbond_stats[5] == "10"  # n counts frames, not events
    assert float(hbond_stats[6]) == pytest.approx(0.3)  # 3 events / 10 frames, not / 2


def test_collector_warns_when_a_trial_has_no_frame_dense_source(tmp_path: Path, caplog) -> None:
    """An event-only trial gets an inferred axis, and says so.

    A binder leg carrying only event tables has no RMSD series to take a frame
    axis from. The union of its event tables is the best available guess, but it
    cannot recover trailing frames in which nothing happened -- so the counts may
    still be biased upward, and that has to be visible in the log rather than
    silently assumed away.
    """
    directory = tmp_path / "run"
    directory.mkdir()
    csv_path = _write_full_hbond_csv(directory, [_hbond_event(0, 0.0, 12), _hbond_event(1, 10.0, 12)])
    system_artifacts = SystemArtifacts(
        _id="sys",
        data={"scope_hbonds_t1_complex_abfe_last": ArtifactContainer("sys", [ProteinLigandHBondCSVFile(csv_path)])},
    )
    node = ScopeTrialCollector(
        wnid="scope_trial_collect",
        provenance={"scope_hbonds_t1_complex_abfe_last": {"env": "complex", "trial": 1, "stage": "", "lambda": ""}},
    )

    with caplog.at_level(logging.WARNING):
        result = node.run(system_artifacts, cwd=tmp_path, sysname="sys")

    assert "no frame-dense source" in caplog.text
    _header, rows = _read_csv(Path(result[ScopeTrialSummaryCSV.__name__].filepath))
    assert len(rows) == 2


def test_collector_takes_no_trial_metric_from_dihedrals(tmp_path: Path, caplog) -> None:
    """Torsions declare no trial metric: a mean over every torsion is meaningless.

    The omission is deliberate and logged at INFO, not a silent drop.
    """
    directory = tmp_path / "run"
    directory.mkdir()
    dat_path = _write_rmsd_dat(directory, LigandRMSDDataFile.prefix, [1.0, 2.0])
    dihedral_path = directory / f"{LigandRotatableBondDihedralsCSVFile.prefix}_sys.csv"
    with dihedral_path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(["frame", "time_ps", "bond_index", "torsion_label", "angle_deg"])
        writer.writerow([0, 0.0, 0, "C1-C2-C3-C4", -60.0])
        writer.writerow([1, 10.0, 0, "C1-C2-C3-C4", 65.0])

    key = {"env": "complex", "trial": 1, "stage": "", "lambda": ""}
    system_artifacts = SystemArtifacts(
        _id="sys",
        data={
            "scope_ligand_rmsd_t1_complex_abfe_last": ArtifactContainer("sys", [LigandRMSDDataFile(dat_path)]),
            "scope_dihedrals_t1_complex_abfe_last": ArtifactContainer(
                "sys", [LigandRotatableBondDihedralsCSVFile(dihedral_path)]
            ),
        },
    )
    node = ScopeTrialCollector(
        wnid="scope_trial_collect",
        provenance={
            "scope_ligand_rmsd_t1_complex_abfe_last": key,
            "scope_dihedrals_t1_complex_abfe_last": key,
        },
    )

    with caplog.at_level(logging.INFO):
        result = node.run(system_artifacts, cwd=tmp_path, sysname="sys")

    _header, rows = _read_csv(Path(result[ScopeTrialSummaryCSV.__name__].filepath))
    assert {row[4] for row in rows} == {LigandRMSDDataFile.prefix}
    assert "no trial metric by design" in caplog.text


def test_collector_emits_watpocket_water_count(tmp_path: Path) -> None:
    """Watpocket is a real trial metric again, now that its CSV carries ``time_ps``."""
    directory = tmp_path / "run"
    directory.mkdir()
    watpocket_path = directory / f"{WatpocketCSVFile.prefix}_sys.csv"
    with watpocket_path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(list(WATPOCKET_CSV_HEADER))
        writer.writerow([0, 0.0, 4, "10 11 12 13"])
        writer.writerow([1, 10.0, 6, "10 11 12 13 14 15"])

    system_artifacts = SystemArtifacts(
        _id="sys",
        data={"scope_watpocket_t1_complex_abfe_last": ArtifactContainer("sys", [WatpocketCSVFile(watpocket_path)])},
    )
    node = ScopeTrialCollector(
        wnid="scope_trial_collect",
        provenance={"scope_watpocket_t1_complex_abfe_last": {"env": "complex", "trial": 1, "stage": "", "lambda": ""}},
    )

    result = node.run(system_artifacts, cwd=tmp_path, sysname="sys")
    _header, rows = _read_csv(Path(result[ScopeTrialSummaryCSV.__name__].filepath))

    metric = f"{WatpocketCSVFile.prefix}:water_count"
    assert [row[4] for row in rows] == [metric, metric]
    assert [row[7] for row in rows] == ["4.000000", "6.000000"]
    # The residue-id column is an identifier, not an observable.
    assert not any("resid" in row[4] for row in rows)


def test_collector_warns_and_falls_back_for_an_undeclared_artifact(tmp_path: Path, caplog) -> None:
    """An artifact with no schema still contributes, but names itself in a warning.

    The fallback is the old every-numeric-column behaviour. Keeping it means a
    newly added artifact is not silently dropped; warning means the gap in
    ``SCHEMAS`` does not stay invisible.
    """
    from amberscope.analysis import schema as schema_module

    directory = tmp_path / "run"
    directory.mkdir()
    csv_path = directory / f"{WatpocketCSVFile.prefix}_sys.csv"
    with csv_path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(["frame", "time_ps", "some_new_column"])
        writer.writerow([0, 0.0, 1.5])

    original = dict(schema_module.SCHEMAS)
    schema_module.SCHEMAS.pop(WatpocketCSVFile)
    try:
        system_artifacts = SystemArtifacts(
            _id="sys",
            data={"scope_new_t1_complex_abfe_last": ArtifactContainer("sys", [WatpocketCSVFile(csv_path)])},
        )
        node = ScopeTrialCollector(
            wnid="scope_trial_collect",
            provenance={"scope_new_t1_complex_abfe_last": {"env": "complex", "trial": 1, "stage": "", "lambda": ""}},
        )
        with caplog.at_level(logging.WARNING):
            result = node.run(system_artifacts, cwd=tmp_path, sysname="sys")
    finally:
        schema_module.SCHEMAS.clear()
        schema_module.SCHEMAS.update(original)

    assert "no declared schema" in caplog.text
    _header, rows = _read_csv(Path(result[ScopeTrialSummaryCSV.__name__].filepath))
    assert [row[4] for row in rows] == [f"{WatpocketCSVFile.prefix}:some_new_column"]


def test_collector_rejects_a_bad_confidence_level() -> None:
    with pytest.raises(ValueError, match="confidence_level"):
        ScopeTrialCollector(wnid="scope_trial_collect", confidence_level=1.5)


def test_collector_takes_multiple_artifacts_and_nodes() -> None:
    node = ScopeTrialCollector(wnid="scope_trial_collect")
    assert node.takes_multiple_artifacts is True
    assert node.takes_multiple_nodes is True


def test_collector_writes_a_manifest_describing_both_output_csvs(tmp_path: Path, two_trial_inputs) -> None:
    """The collector's own outputs are described like any other analysis output.

    ``ScopeTrialSummaryCSV`` and ``ScopeTrialStatsCSV`` are the two files a
    downstream consumer is most likely to open without amberscope installed, so
    they are exactly the ones that must not require reading Python source to
    interpret.
    """
    system_artifacts, provenance = two_trial_inputs
    node = ScopeTrialCollector(wnid="scope_trial_collect", provenance=provenance)

    result = node.run(system_artifacts, cwd=tmp_path, sysname="sys")

    assert "ScopeAnalysisManifestJSON" not in result.keys()
    manifest_path = Path(node.work_dir) / manifest_name("sys", node.id)
    assert manifest_path.is_file()

    document = read_manifest(manifest_path)
    assert document["worknode"] == node.id
    listed = {str(entry["path"]) for entry in document["files"]}
    assert listed == {
        Path(result[ScopeTrialSummaryCSV.__name__].filepath).name,
        Path(result[ScopeTrialStatsCSV.__name__].filepath).name,
    }
    # A manifest never describes itself.
    assert manifest_path.name not in listed


def test_collector_manifest_survives_a_skip(tmp_path: Path, two_trial_inputs) -> None:
    """A skipped collector still leaves a valid manifest behind.

    The manifest is derived from the artifacts ``fill_output_artifacts``
    assembles, never required as a pre-existing input -- otherwise the first
    ``_try_and_skip`` after an upgrade would fail and re-run the whole funnel.
    """
    system_artifacts, provenance = two_trial_inputs
    node = ScopeTrialCollector(wnid="scope_trial_collect", provenance=provenance)
    node.run(system_artifacts, cwd=tmp_path, sysname="sys")

    manifest_path = node.work_dir / manifest_name("sys", node.id)
    manifest_path.unlink()
    node.skippable = True

    assert node._try_and_skip("sys", summary_path=node._summary_path("sys"), stats_path=node._stats_path("sys")) is True
    assert manifest_path.exists()
    assert read_manifest(manifest_path)["worknode"] == node.id


# ------------------------------------------------------------- analysis labels


@pytest.fixture
def two_ligand_inputs(tmp_path: Path) -> tuple[SystemArtifacts, dict[str, dict[str, object]]]:
    """One trial, one window, two ligands -- the dual-topology RBFE shape.

    Both nodes carry the *same* provenance: the ligand identity deliberately does
    not travel in the trial key, only in the metric name.
    """
    work_dir = tmp_path / "t1"
    work_dir.mkdir()

    lig1 = work_dir / "ligand-rmsd@lig1.dat"
    lig2 = work_dir / "ligand-rmsd@lig2.dat"
    for path, values in ((lig1, [1.0, 1.0, 1.0]), (lig2, [3.0, 3.0, 3.0])):
        lines = ["# frame time_ps value"]
        lines += [f"{frame} {frame * 10.0:.1f} {value:.6f}" for frame, value in enumerate(values)]
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    key: dict[str, object] = {"env": "complex", "trial": 1, "stage": "vdw", "lambda": "1.00000"}
    system_artifacts = SystemArtifacts(
        _id="sys",
        data={
            "scope_ligand_rmsd_t1_complex_rbfeopt_last_lig1": ArtifactContainer("sys", [LigandRMSDDataFile(lig1)]),
            "scope_ligand_rmsd_t1_complex_rbfeopt_last_lig2": ArtifactContainer("sys", [LigandRMSDDataFile(lig2)]),
        },
    )
    provenance: dict[str, dict[str, object]] = {
        "scope_ligand_rmsd_t1_complex_rbfeopt_last_lig1": dict(key),
        "scope_ligand_rmsd_t1_complex_rbfeopt_last_lig2": dict(key),
    }
    return system_artifacts, provenance


def test_two_labeled_ligands_produce_distinct_metrics(tmp_path: Path, two_ligand_inputs) -> None:
    system_artifacts, provenance = two_ligand_inputs
    node = ScopeTrialCollector(wnid="scope_trial_collect", provenance=provenance)

    result = node.run(system_artifacts, cwd=tmp_path, sysname="sys")

    _, rows = _read_csv(Path(result[ScopeTrialSummaryCSV.__name__].filepath))
    assert {row[4] for row in rows} == {"ligand-rmsd@lig1", "ligand-rmsd@lig2"}
    # Same trial key on both, as designed: the four provenance columns are identical.
    assert {tuple(row[:4]) for row in rows} == {("complex", "1", "vdw", "1.00000")}


def test_labeled_metrics_are_not_pooled_in_the_stats(tmp_path: Path, two_ligand_inputs) -> None:
    """``n`` must be the frame count, not twice it.

    ``build_stats_rows`` groups on ``(env, trial, stage, lambda, metric)``. Before
    the label, both ligands shared all five, so one group held both series: ``n``
    doubled and the mean was the average *across ligands* -- a physically
    meaningless number reported as if it were one ligand's RMSD. The exact values
    are asserted rather than just the inequality, so a regression cannot hide in a
    plausible-looking average.
    """
    system_artifacts, provenance = two_ligand_inputs
    node = ScopeTrialCollector(wnid="scope_trial_collect", provenance=provenance)

    result = node.run(system_artifacts, cwd=tmp_path, sysname="sys")

    header, rows = _read_csv(Path(result[ScopeTrialStatsCSV.__name__].filepath))
    by_metric = {row[4]: dict(zip(header, row)) for row in rows}

    assert set(by_metric) == {"ligand-rmsd@lig1", "ligand-rmsd@lig2"}
    assert by_metric["ligand-rmsd@lig1"]["n"] == "3", "3 frames, not 6 -- the two ligands must not pool"
    assert by_metric["ligand-rmsd@lig2"]["n"] == "3"
    assert float(by_metric["ligand-rmsd@lig1"]["mean"]) == pytest.approx(1.0)
    assert float(by_metric["ligand-rmsd@lig2"]["mean"]) == pytest.approx(3.0)


def test_both_ligands_share_one_trial_frame_axis(tmp_path: Path, two_ligand_inputs) -> None:
    """One axis for the pair, because both were sliced from the same trajectory.

    ``_build_frame_index`` groups by ``(env, trial, stage, lambda)``, which is
    identical for the two ligands, and ``frame_index`` takes the first usable
    source rather than the union. That reads like a bug and is not one: the two
    series are per-frame measurements of the same frames.
    """
    system_artifacts, provenance = two_ligand_inputs
    node = ScopeTrialCollector(wnid="scope_trial_collect", provenance=provenance)

    result = node.run(system_artifacts, cwd=tmp_path, sysname="sys")

    _, rows = _read_csv(Path(result[ScopeTrialSummaryCSV.__name__].filepath))
    lig1_frames = [row[5] for row in rows if row[4] == "ligand-rmsd@lig1"]
    lig2_frames = [row[5] for row in rows if row[4] == "ligand-rmsd@lig2"]
    assert lig1_frames == lig2_frames == ["0", "1", "2"]
