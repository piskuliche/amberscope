"""The one-call local rerun: trial folders in, a wired pipeline out."""

from __future__ import annotations

from pathlib import Path

import pytest

from amberscope.injection import AnalysisSpec
from amberscope.rerun.local import LocalTrial, local_rerun_pipeline

from ._backup_harness import SYSNAME, write_source_files


def _trials(root: Path) -> list[LocalTrial]:
    trials = []
    for number in (1, 2):
        for leg in ("complex", "binder"):
            directory = write_source_files(root / f"t{number}_{leg}", SYSNAME, prefix=leg)
            trials.append(LocalTrial(directory, number, leg))
    return trials


def test_local_rerun_builds_the_same_graph_shape_as_a_live_injection(tmp_path: Path) -> None:
    pipeline = local_rerun_pipeline(
        SYSNAME, _trials(tmp_path / "run"), out=tmp_path / "rerun", spec=AnalysisSpec.rmsd()
    )

    ids = sorted(node.id for node in pipeline.flow.nodes)
    assert [i for i in ids if i.startswith("t")] == [
        "t1_binder_abfe",
        "t1_complex_abfe",
        "t2_binder_abfe",
        "t2_complex_abfe",
    ]
    # Four RMSD analyses on each complex window, the ligand RMSD alone on each ligand-only window.
    analysis = [i for i in ids if i.startswith("scope_") and "rmsd" in i]
    assert len(analysis) == 2 * 2 * 4 + 2 * 2 * 1
    assert "scope_ligand_pose_rmsd_t1_complex_abfe_first" in ids
    assert not any(i.startswith("scope_ligand_pose_rmsd_t1_binder") for i in ids)
    assert (tmp_path / "rerun" / SYSNAME / "artifactmap.yaml").is_file()


def test_local_rerun_leaves_the_trial_folders_untouched(tmp_path: Path) -> None:
    trials = _trials(tmp_path / "run")
    before = {path: path.stat().st_mtime_ns for item in trials for path in Path(item.directory).iterdir()}
    local_rerun_pipeline(SYSNAME, trials, out=tmp_path / "rerun", spec=AnalysisSpec.ligand_rmsd())
    after = {path: path.stat().st_mtime_ns for item in trials for path in Path(item.directory).iterdir()}
    assert after == before


def test_replica_exchange_diagnostics_attach_once_per_trial(tmp_path: Path) -> None:
    pipeline = local_rerun_pipeline(
        SYSNAME, _trials(tmp_path / "run"), out=tmp_path / "rerun", spec=AnalysisSpec.rem(), collect=False, report=False
    )
    ids = [node.id for node in pipeline.flow.nodes if node.id.startswith("scope_rem_")]
    assert len(ids) == 4 * 11
    assert not any(i.startswith("scope_slice") for i in (node.id for node in pipeline.flow.nodes))


def test_replica_exchange_diagnostics_need_a_log_in_every_trial_folder(tmp_path: Path) -> None:
    trials = _trials(tmp_path / "run")
    for path in Path(trials[1].directory).glob("remd_*.log"):
        path.unlink()
    with pytest.raises(ValueError, match="none found for: t1_binder"):
        local_rerun_pipeline(
            SYSNAME, trials, out=tmp_path / "rerun", spec=AnalysisSpec.rem(), collect=False, report=False
        )
    assert not (tmp_path / "rerun").exists()


def test_local_rerun_refuses_bad_trial_lists(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="at least one"):
        local_rerun_pipeline(SYSNAME, [], out=tmp_path / "rerun")
    trials = _trials(tmp_path / "run")
    with pytest.raises(ValueError, match="more than once"):
        local_rerun_pipeline(SYSNAME, [trials[0], trials[0]], out=tmp_path / "rerun")
    with pytest.raises(FileNotFoundError, match="does not exist"):
        local_rerun_pipeline(SYSNAME, [LocalTrial(tmp_path / "missing", 1, "complex")], out=tmp_path / "rerun")
