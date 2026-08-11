"""``ScopeRerunSource`` -- one archived trial re-emitted as ``LambdaMDRun`` output."""

from __future__ import annotations

import pickle
from pathlib import Path

import pytest

from amberscope.rerun import fetch, stage
from amberscope.rerun.index import index_backup_url
from amberscope.worknodes.rerunsource import DEFAULT_STAGE, OUTPUT_ARTIFACT_TYPES, ScopeRerunSource

from tests.rerun._backup_harness import (
    BUCKET,
    LAMBDAS,
    PREFIX,
    SYSNAME,
    FakeS3Client,
    FakeS3Mover,
    build_backup_tree,
    write_source_files,
)


@pytest.fixture
def backup_root(tmp_path: Path) -> Path:
    """A synthetic bucket root holding one two-trial run group.

    Declared here rather than pulled in from ``tests/rerun/conftest.py``: registering
    that conftest as a plugin makes pytest load it twice in a full-suite run.
    """
    build_backup_tree(tmp_path / "bucket", write_source_files(tmp_path / "_originals"))
    return tmp_path / "bucket"


@pytest.fixture
def staged(backup_root: Path, tmp_path: Path) -> stage.StagedRun:
    s3_client = FakeS3Client(backup_root)
    s3_mover = FakeS3Mover(backup_root)
    index = index_backup_url(s3_client, f"s3://{BUCKET}/{PREFIX}")
    group = index.only_group()
    stage_root = tmp_path / "stage"
    plan = fetch.build_download_plan(
        group.select(roles=fetch.roles_for()),
        index=index,
        dest_root=stage.trials_root_for(stage_root, group.group),
    )
    fetch.run_download_plan(plan, s3_mover)
    return stage.stage_run_group(group, stage_root=stage_root, flow_name=group.resolve_flow_name())


def _build(staged: stage.StagedRun, tmp_path: Path, index: int = 0, **kwargs) -> ScopeRerunSource:
    trial = staged.trials[index]
    node = ScopeRerunSource(
        trial.node_id,
        trial_dir=trial.directory,
        trial=trial.trial,
        leg=trial.leg,
        env=trial.env,
        logger=False,
        **kwargs,
    )
    work_dir = tmp_path / f"wd_{trial.node_id}"
    work_dir.mkdir(parents=True, exist_ok=True)
    node.work_dir = work_dir
    return node


# ---------------------------------------------------------------------------
# Identity
# ---------------------------------------------------------------------------


def test_the_node_id_is_the_reconstructed_production_id(staged: stage.StagedRun, tmp_path: Path) -> None:
    """``inject_analysis`` builds every analysis id from the target node's id."""
    node = _build(staged, tmp_path)
    assert node.id == "t0_complex_abfeproduction"


def test_provenance_is_exposed_on_the_instance(staged: stage.StagedRun, tmp_path: Path) -> None:
    """``selectors._describe`` reads these off the live instance before the wnid regex,
    and ``exchange_trials`` reads ``exchange`` at DAG-build time."""
    node = _build(staged, tmp_path, exchange=True)
    assert (node.trial, node.env, node.stage, node.reverse, node.exchange) == (0, "complex", DEFAULT_STAGE, False, True)


def test_an_unknown_environment_is_refused_at_construction(staged: stage.StagedRun) -> None:
    """An env absent from ``ENV_CAPABILITIES`` means *no* gating, not safe gating."""
    with pytest.raises(ValueError, match="must be 'complex' or 'binder'"):
        ScopeRerunSource(
            "t0_binder_src_cbfe",
            trial_dir=staged.trials[0].directory,
            trial=0,
            leg="binder_src",
            env="binder_src",
            logger=False,
        )


# ---------------------------------------------------------------------------
# Emission
# ---------------------------------------------------------------------------


def test_it_emits_what_a_lambda_md_run_emits(staged: stage.StagedRun, tmp_path: Path) -> None:
    node = _build(staged, tmp_path)
    emitted = node._run(cwd=tmp_path, sysname=SYSNAME)
    assert {type(a).__name__ for a in emitted} == {
        "ComplexProteinLigandTopology",
        "ComplexProteinLigandTrajectoryNCStates",
        "ComplexProteinLigandRestartStates",
        "ComplexProteinLigandMdoutStates",
        "ComplexProteinLigandReferenceRestart",
        "Remlog",
    }


def test_every_emitted_type_is_declared_as_an_output(staged: stage.StagedRun, tmp_path: Path) -> None:
    """``@worknodehelper`` validates every output against ``output_artifact_types``.

    A type that is emitted but not declared raises ``WorkNodeError`` from
    ``run_wrapper`` -- *after* ``_run`` succeeded, so calling ``_run`` directly (as
    the tests above do) does not catch it. This one is declarative and does.
    """
    node = _build(staged, tmp_path)
    for artifact in node._run(cwd=tmp_path, sysname=SYSNAME):
        assert isinstance(artifact, OUTPUT_ARTIFACT_TYPES), (
            f"{type(artifact).__name__} is emitted but not declared in OUTPUT_ARTIFACT_TYPES"
        )


def test_the_states_collections_carry_every_lambda_window(staged: stage.StagedRun, tmp_path: Path) -> None:
    node = _build(staged, tmp_path)
    emitted = node._run(cwd=tmp_path, sysname=SYSNAME)
    trajectory = next(a for a in emitted if type(a).__name__.endswith("TrajectoryNCStates"))
    assert sorted(trajectory.states) == sorted(LAMBDAS)


def test_provenance_is_stamped_onto_every_emitted_artifact(staged: stage.StagedRun, tmp_path: Path) -> None:
    """``ScopeStateSlice._read_provenance`` reads them off the ``BaseMdoutStates``."""
    node = _build(staged, tmp_path, exchange=True)
    for artifact in node._run(cwd=tmp_path, sysname=SYSNAME):
        assert artifact.trial == 0
        assert artifact.stage == DEFAULT_STAGE
        assert artifact.reverse is False


def test_the_trajectory_is_linked_and_everything_else_is_copied(staged: stage.StagedRun, tmp_path: Path) -> None:
    node = _build(staged, tmp_path)
    node._run(cwd=tmp_path, sysname=SYSNAME)
    for path in node.work_dir.glob("*.nc"):
        assert path.is_symlink()
        assert not Path(path.readlink()).is_absolute()
    for path in node.work_dir.glob("*.mdout"):
        assert not path.is_symlink()


def test_auxiliary_files_never_become_artifacts(staged: stage.StagedRun, tmp_path: Path) -> None:
    """``lambda.sch``, ``rest.in``, the groupfile and the ``.mdin`` set are staged on
    disk but are filename-resolution hazards, and nothing downstream consumes them."""
    node = _build(staged, tmp_path)
    node._run(cwd=tmp_path, sysname=SYSNAME)
    materialized = {p.name for p in node.work_dir.iterdir()}
    for name in ("lambda.sch", "rest.in", f"{SYSNAME}.groupfile", "LambdaMDRun_0.00000.mdin"):
        assert name not in materialized


def test_a_rerun_over_an_existing_work_dir_does_not_write_through_a_stale_link(
    staged: stage.StagedRun, tmp_path: Path
) -> None:
    """``shutil.copy2`` opens the destination with ``open(dst, "wb")``.

    A leftover link from a previous run would make it write *through* into the staged
    source, corrupting the backup copy every other trial also reads.
    """
    node = _build(staged, tmp_path)
    node._run(cwd=tmp_path, sysname=SYSNAME)
    original = (staged.trials[0].directory / f"remd_{SYSNAME}.log").read_text()
    # Fake a stale link where a copied file belongs.
    stale = node.work_dir / f"remd_{SYSNAME}.log"
    stale.unlink()
    stale.symlink_to(staged.trials[0].directory / f"remd_{SYSNAME}.log")
    node._run(cwd=tmp_path, sysname=SYSNAME)
    assert not stale.is_symlink()
    assert (staged.trials[0].directory / f"remd_{SYSNAME}.log").read_text() == original


def test_a_truncated_mdout_does_not_discard_the_trial(staged: stage.StagedRun, tmp_path: Path) -> None:
    """``BaseMdoutStates`` defaults to ``check=True`` and raises ``BadMDout``.

    That check belongs to a live run, where it catches an MD job that died. Here the
    run finished (or did not, months ago), the trajectory is still analyzable, and the
    only thing amberscope reads off the collection is a provenance stamp this node
    sets itself -- so the check is off and the window survives.
    """
    for path in staged.trials[0].directory.glob("*.mdout"):
        path.write_text("truncated\n", encoding="utf-8")
    node = _build(staged, tmp_path)
    emitted = node._run(cwd=tmp_path, sysname=SYSNAME)
    assert any(type(a).__name__.endswith("MdoutStates") for a in emitted)


def test_a_missing_topology_fails_loudly(staged: stage.StagedRun, tmp_path: Path) -> None:
    for path in staged.trials[0].directory.glob("*.parm7"):
        path.unlink()
    node = _build(staged, tmp_path)
    with pytest.raises(ValueError, match="found no topology"):
        node._run(cwd=tmp_path, sysname=SYSNAME)


def test_a_vanished_trial_directory_fails_loudly(staged: stage.StagedRun, tmp_path: Path) -> None:
    node = _build(staged, tmp_path)
    node.trial_dir = tmp_path / "gone"
    with pytest.raises(FileNotFoundError, match="does not exist"):
        node._run(cwd=tmp_path, sysname=SYSNAME)


# ---------------------------------------------------------------------------
# Template methods
# ---------------------------------------------------------------------------


def test_it_never_skips(staged: stage.StagedRun, tmp_path: Path) -> None:
    assert _build(staged, tmp_path)._try_and_skip(SYSNAME) is False


def test_fill_output_artifacts_rebuilds_from_the_work_dir(staged: stage.StagedRun, tmp_path: Path) -> None:
    node = _build(staged, tmp_path)
    first = {type(a).__name__ for a in node._run(cwd=tmp_path, sysname=SYSNAME)}
    second = {type(a).__name__ for a in node.fill_output_artifacts(SYSNAME)}
    assert first == second


def test_the_node_is_picklable(staged: stage.StagedRun, tmp_path: Path) -> None:
    """A pipeline is checkpointed by pickling every node."""
    node = _build(staged, tmp_path, exchange=True)
    restored = pickle.loads(pickle.dumps(node))
    assert restored.id == node.id
    assert restored.trial_dir == node.trial_dir
    assert restored.exchange is True
