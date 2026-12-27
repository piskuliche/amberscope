"""Staging a fetched backup as a ``Pipeline``-shaped tree.

The assertions that matter are the platform constraints the layout is chosen
against: ``scan_system_dirs`` never sees ``__trials__`` (K2), ``SystemDirOK``
accepts the seed (K3), ``Pipeline.root`` only ever flattens the seed (K1/K7), and
``artifactmap.yaml`` is an allow-list that keeps ``.mdout`` and friends away from the
filename scan (K5).
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from amberstudio.artifacts import ArtifactMap, ComplexProteinLigandTopology, Remlog

from amberscope.rerun import fetch, stage
from amberscope.rerun.index import index_backup_url

from tests.rerun._backup_harness import BUCKET, LAMBDAS, PREFIX, SYSNAME, FakeS3Client, FakeS3Mover


@pytest.fixture
def staged(s3_client: FakeS3Client, s3_mover: FakeS3Mover, tmp_path: Path) -> stage.StagedRun:
    """A fully fetched and staged two-trial run group."""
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


# ---------------------------------------------------------------------------
# Classification
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "kind"),
    [
        ("complex_jmc28.parm7", stage.KIND_TOPOLOGY),
        ("complex_jmc28_0.00000.nc", stage.KIND_TRAJECTORY),
        ("complex_jmc28_0.00000.rst7", stage.KIND_RESTART),
        ("complexref_jmc28.rst7", stage.KIND_REFERENCE),
        ("binderref_jmc28.rst7", stage.KIND_REFERENCE),
        ("remd_jmc28.log", stage.KIND_REMLOG),
        ("complex_jmc28_0.00000.mdout", stage.KIND_MDOUT),
        ("LambdaMDRun_0.00000.mdin", stage.KIND_AUXILIARY),
        ("lambda.sch", stage.KIND_AUXILIARY),
        ("jmc28.groupfile", stage.KIND_AUXILIARY),
        ("rest.in", stage.KIND_AUXILIARY),
        ("node.log", stage.KIND_UNKNOWN),
    ],
)
def test_classify_file(name: str, kind: str) -> None:
    assert stage.classify_file(Path(name)) == kind


def test_a_reference_restart_is_not_mistaken_for_a_lambda_window() -> None:
    """``complexref_x.rst7`` and ``complex_x_0.00000.rst7`` differ only in the stem tail.

    Getting this wrong puts the reference structure into the ``*RestartStates`` glob.
    """
    assert stage.classify_file(Path("complex_jmc28_0.00000.rst7")) == stage.KIND_RESTART
    assert stage.classify_file(Path("complexref_jmc28.rst7")) == stage.KIND_REFERENCE
    # A production trial's own folder carries the λ key on the reference too.
    assert stage.classify_file(Path("complexref_jmc28_0.00000.rst7")) == stage.KIND_REFERENCE
    assert stage.classify_file(Path("binderref_jmc28_0.00000.rst7")) == stage.KIND_REFERENCE


# ---------------------------------------------------------------------------
# The staged tree
# ---------------------------------------------------------------------------


def test_the_tree_has_one_system_dir_and_a_trials_sidecar(staged: stage.StagedRun) -> None:
    assert staged.sysname == SYSNAME
    assert staged.cwd.name == staged.group.name
    assert sorted(p.name for p in staged.cwd.iterdir()) == [stage.TRIALS_DIRNAME, SYSNAME]
    assert sorted(p.name for p in staged.system_dir.iterdir()) == ["__seed__", "artifactmap.yaml"]


def test_the_trials_sidecar_is_invisible_to_the_system_scanner(staged: stage.StagedRun) -> None:
    """K2: ``scan_system_dirs`` skips ``__*``.

    Without the leading underscores ``__trials__`` would be scanned as a system, and
    its name contains ``_``, which ``scan_system_dirs`` raises ``InvalidPipeline`` on.
    """
    from amberstudio.pipeline import Pipeline
    from amberstudio.schedulers import ReferenceScheduler

    pipeline = Pipeline(name="rerun", cwd=staged.cwd, scheduler=ReferenceScheduler(), ignore_checkpoint=True)
    systems = pipeline.scan_system_dirs(only_systems=staged.only_systems)
    assert list(systems) == [SYSNAME]
    # And without the `only_systems` guard too, so the skip is doing the work.
    assert list(pipeline.scan_system_dirs()) == [SYSNAME]


def test_the_seed_satisfies_the_system_dir_contract(staged: stage.StagedRun) -> None:
    """K3: ``SystemDirOK`` needs a structure or a trajectory; a remlog-only dir is rejected."""
    from amberstudio.pipeline import Pipeline
    from amberstudio.schedulers import ReferenceScheduler

    pipeline = Pipeline(name="rerun", cwd=staged.cwd, scheduler=ReferenceScheduler(), ignore_checkpoint=True)
    artifacts = pipeline.add_system_dir(staged.system_dir)
    names = {type(a).__name__ for a in artifacts}
    assert "ComplexProteinLigandTopology" in names
    assert "ComplexProteinLigandTrajectoryNCStates" in names


def test_the_seed_is_a_symlinked_view_not_a_copy(staged: stage.StagedRun) -> None:
    """Endpoint trajectories are the largest thing in a backup; the seed aliases them."""
    trajectories = sorted(staged.seed_dir.glob("*.nc"))
    assert trajectories
    for path in trajectories:
        assert path.is_symlink()
        assert not Path(path.readlink()).is_absolute(), "an absolute target breaks when the tree moves"
        assert path.resolve().is_relative_to(staged.trials_root)


def test_only_the_seed_reaches_the_flattening_root(staged: stage.StagedRun) -> None:
    """K1/K7: ``Pipeline.root`` symlinks every starting artifact into ONE directory.

    Both trials hold ``complex_<sys>_<lambda>.nc`` under identical basenames, so if
    per-trial payload were a starting artifact one trial would silently overwrite the
    other. It is not: only ``__seed__`` is declared.
    """
    declared = yaml.safe_load(staged.artifact_map_path.read_text())
    paths = [p for entry in declared["artifacts"] for p in ([entry["file"]] if "file" in entry else entry["files"])]
    assert paths
    assert all(path.startswith(f"{stage.SEED_DIRNAME}/") for path in paths)


# ---------------------------------------------------------------------------
# The artifact map as an allow-list (K5)
# ---------------------------------------------------------------------------


def test_the_map_declares_exactly_the_declared_kinds(staged: stage.StagedRun) -> None:
    declared = yaml.safe_load(staged.artifact_map_path.read_text())
    assert {entry["class"] for entry in declared["artifacts"]} == {
        "ComplexProteinLigandTopology",
        "ComplexProteinLigandTrajectoryNCStates",
        "ComplexProteinLigandRestartStates",
        "ComplexProteinLigandReferenceRestart",
        "Remlog",
    }


def test_mdout_and_friends_are_staged_but_never_declared(staged: stage.StagedRun) -> None:
    """K5: the filename scan instantiates ``.mdout`` with ``check=True`` and does not
    catch ``MissingTagsError``/``NonmatchingTagsError``. Declaring nothing is how the
    map dodges it; the files still reach ``ScopeRerunSource`` through ``__trials__``."""
    declared_names = {
        Path(p).name
        for entry in yaml.safe_load(staged.artifact_map_path.read_text())["artifacts"]
        for p in ([entry["file"]] if "file" in entry else entry["files"])
    }
    trial_dir = staged.trials[0].directory
    staged_names = {p.name for p in trial_dir.iterdir()}
    for undeclared in ("lambda.sch", "rest.in", f"{SYSNAME}.groupfile", "LambdaMDRun_0.00000.mdin"):
        assert undeclared in staged_names
        assert undeclared not in declared_names
    assert any(name.endswith(".mdout") for name in staged_names)
    assert not any(name.endswith(".mdout") for name in declared_names)
    assert not any(name.endswith(".mdout") for name in (p.name for p in staged.seed_dir.iterdir()))


def test_the_written_map_round_trips_through_the_platform_loader(staged: stage.StagedRun) -> None:
    resolution = ArtifactMap.from_filepath(staged.artifact_map_path).resolve_artifacts(staged.system_dir)
    assert len(resolution.artifacts) == 5
    assert resolution.unclaimed_count == 1, "only artifactmap.yaml itself is unclaimed"


def test_the_class_lookup_is_guarded_against_registry_drift(tmp_path: Path) -> None:
    """The guard rail on a lookup that is driven by node ids, not by filenames."""
    path = tmp_path / "complex_jmc28.parm7"
    path.write_text("x", encoding="utf-8")
    stage.assert_candidate_class(ComplexProteinLigandTopology, path)
    with pytest.raises(ValueError, match="lists no such candidate"):
        stage.assert_candidate_class(Remlog, path)


def test_artifact_class_lookup_covers_both_legs() -> None:
    assert stage.artifact_class_for(stage.KIND_TOPOLOGY, "complex").__name__ == "ComplexProteinLigandTopology"
    assert stage.artifact_class_for(stage.KIND_TOPOLOGY, "complex", "nucleic").__name__ == (
        "ComplexNucleicLigandTopology"
    )
    assert stage.artifact_class_for(stage.KIND_TOPOLOGY, "binder").__name__ == "BinderLigandTopology"
    with pytest.raises(KeyError):
        stage.artifact_class_for(stage.KIND_TOPOLOGY, "target")


# ---------------------------------------------------------------------------
# Trials
# ---------------------------------------------------------------------------


def test_every_trial_gets_a_reconstructed_md_node_id(staged: stage.StagedRun) -> None:
    """The id is what makes a rerun's S3 key set equal to a live run's."""
    assert [t.node_id for t in staged.trials] == [
        "t0_complex_abfeproduction",
        "t1_complex_abfeproduction",
    ]
    assert all(t.env == "complex" for t in staged.trials)


def test_the_archives_are_unwrapped_in_place(staged: stage.StagedRun) -> None:
    trial_dir = staged.trials[0].directory
    assert not list(trial_dir.glob("*.tar.zst"))
    assert (trial_dir / f"remd_{SYSNAME}.log").is_file()
    assert len(list(trial_dir.glob("*.nc"))) == len(LAMBDAS)


def test_an_incomplete_trial_raises_by_default(staged: stage.StagedRun, s3_client: FakeS3Client) -> None:
    for path in staged.trials[1].directory.glob("*.parm7"):
        path.unlink()
    group = index_backup_url(s3_client, f"s3://{BUCKET}/{PREFIX}").only_group()
    with pytest.raises(ValueError, match="missing a topology"):
        stage.stage_run_group(
            group,
            stage_root=staged.cwd.parent,
            flow_name=group.resolve_flow_name(),
        )


def test_a_relaxed_run_skips_the_incomplete_trial(staged: stage.StagedRun, s3_client: FakeS3Client) -> None:
    for path in staged.trials[1].directory.glob("*.parm7"):
        path.unlink()
    group = index_backup_url(s3_client, f"s3://{BUCKET}/{PREFIX}").only_group()
    relaxed = stage.stage_run_group(
        group,
        stage_root=staged.cwd.parent,
        flow_name=group.resolve_flow_name(),
        strict_trials=False,
    )
    assert [t.trial for t in relaxed.trials] == [0]
    assert relaxed.skipped == [(1, "complex")]


def test_staging_an_unfetched_group_says_so(s3_client: FakeS3Client, tmp_path: Path) -> None:
    group = index_backup_url(s3_client, f"s3://{BUCKET}/{PREFIX}").only_group()
    with pytest.raises(FileNotFoundError, match="Run the download plan"):
        stage.stage_run_group(group, stage_root=tmp_path / "empty", flow_name=group.resolve_flow_name())


def test_an_explicitly_empty_trial_selection_is_distinct_from_none(
    staged: stage.StagedRun, s3_client: FakeS3Client
) -> None:
    """``trials=()`` must mean "stage nothing", not "``trials`` was not passed".

    ``stage_run_group`` reads ``trials is not None`` to decide whether to fall back
    to every pair the group holds; an empty-but-not-``None`` iterable has to be
    honoured as a real (if useless) restriction, the same contract
    ``BackupGroup.select(roles=())`` already keeps at the index layer.
    """
    group = index_backup_url(s3_client, f"s3://{BUCKET}/{PREFIX}").only_group()
    with pytest.raises(FileNotFoundError, match="No usable staged trials"):
        stage.stage_run_group(
            group,
            stage_root=staged.cwd.parent,
            flow_name=group.resolve_flow_name(),
            trials=(),
        )
