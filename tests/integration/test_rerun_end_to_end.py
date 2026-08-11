"""Integration: a synthesized S3 backup, re-analysed by the real runner.

The backup tree is **synthesized in ``tmp_path``** from amberstudio's existing
``lambda_t1_complex_abfeproduction/complex`` fixture -- a genuine ``LambdaMDRun``
work directory with ``complex_jmc28_*.{nc,rst7,mdout}``, ``complex_jmc28.parm7``,
``complexref_jmc28.rst7`` and ``remd_jmc28.log``.  Nothing is written under any
repository's ``tests/data/integration/**``; amberscope owns no benchmark data
(``codebase-docs/testing.md``).

Everything below the S3 boundary is real: a real ``Pipeline``, a real
``ReferenceScheduler``, real artifact resolution through ``artifactmap.yaml``, real
``ScopeStateSlice`` slicing, real analysis work nodes.  Only ``S3Mover`` and the
boto3 client are faked, by a directory-backed stand-in.
"""

from __future__ import annotations

import shutil
import tarfile
from pathlib import Path
from typing import Any

import pytest
import zstandard as zstd

from amberscope.injection import AnalysisSpec, LigandTarget
from amberscope.rerun import runner as rr
from amberscope.rerun.stage import SEED_DIRNAME, TRIALS_DIRNAME

pytestmark = [
    pytest.mark.integration_test,
    pytest.mark.skipif(
        not rr.HAS_S3_SUPPORT,
        reason="amberstudio's S3 stack is unavailable (boto3 not installed)",
    ),
]

SYSNAME = "jmc28"
UNIQUE_HASH = "a1b2c3d4"
DATE = "2026-06-30"
GROUP_NAME = f"{SYSNAME}-{UNIQUE_HASH}-{DATE}"
BUCKET = "integration-bucket"
PREFIX = "backup"
FLOW_NAME = "abfeproduction"
BACKUP_URL = f"s3://{BUCKET}/{PREFIX}"
ANALYSIS_URL = f"s3://{BUCKET}/analysis"
TRIALS = (1, 2)

#: The fixture's endpoint windows; a real backup carries only these two.
ENDPOINT_LAMBDAS = ("0.00000", "0.20000")

#: Copied raw by ``S3Backup``; everything else is wrapped in a single-file ``.tar.zst``.
_RAW_SUFFIXES = (".nc", ".dcd")

#: Present in the fixture work dir but never an *artifact*, so never in a backup.
_NOT_ARTIFACTS = ("artifactmap.yaml", "node.log")
_NOT_ARTIFACT_PREFIXES = ("logfile.", "mdinfo.", "in_")


def _wrap(source: Path, destination: Path) -> None:
    """Reproduce ``BaseS3Backup._write_zstd``: one flat member per archive."""
    destination.parent.mkdir(parents=True, exist_ok=True)
    cctx = zstd.ZstdCompressor(level=1)
    with open(destination, "wb") as out:
        with cctx.stream_writer(out) as compressor:
            with tarfile.open(fileobj=compressor, mode="w") as tar:
                tar.add(source, arcname=source.name)


def _is_backed_up(path: Path) -> bool:
    """Whether the fixture file would have been an artifact reaching the uploader."""
    if path.name in _NOT_ARTIFACTS or path.name.startswith(_NOT_ARTIFACT_PREFIXES):
        return False
    return path.is_file()


@pytest.fixture
def synthetic_backup(abfe_complex_fixture: Path, tmp_path: Path) -> Path:
    """Build a post-``b3f1506`` backup tree from the real fixture.

    Two trials, each with the two node directories a live ``FlowABFEProduction`` run
    produces for the complex leg: the ``t{n}_complex`` "out" filter (everything but
    the trajectories) and the ``t{n}_complex_trajs`` endpoint filter (endpoint ``.nc``
    only). Plus the bare captured-script object, which is where convention B's flow
    name is recovered from.
    """
    root = tmp_path / "bucket"
    group_dir = root / PREFIX / GROUP_NAME

    bulk_sources = [
        p for p in sorted(abfe_complex_fixture.iterdir()) if _is_backed_up(p) and p.suffix not in _RAW_SUFFIXES
    ]
    endpoint_sources = [abfe_complex_fixture / f"complex_{SYSNAME}_{lam}.nc" for lam in ENDPOINT_LAMBDAS]
    assert bulk_sources, "the fixture should carry the non-trajectory artifacts"
    assert all(path.is_file() for path in endpoint_sources)

    for trial in TRIALS:
        bulk = group_dir / f"t{trial}_complex-{GROUP_NAME}"
        for source in bulk_sources:
            _wrap(source, bulk / f"{source.name}.tar.zst")

        endpoint = group_dir / f"t{trial}_complex_trajs-{GROUP_NAME}"
        endpoint.mkdir(parents=True, exist_ok=True)
        for source in endpoint_sources:
            shutil.copy2(source, endpoint / source.name)

    (group_dir / f"run-s3backup_{FLOW_NAME}-{GROUP_NAME}.py").write_text("# captured\n", encoding="utf-8")
    return root


class _DirectoryS3Client:
    """``list_objects_v2`` over a directory tree."""

    def __init__(self, root: Path) -> None:
        self.root = Path(root)

    def get_paginator(self, name: str) -> "_DirectoryS3Client":
        assert name == "list_objects_v2"
        return self

    def paginate(self, Bucket: str, Prefix: str) -> Any:  # noqa: N803
        del Bucket
        contents = []
        for path in sorted(self.root.rglob("*")):
            if not path.is_file():
                continue
            key = path.relative_to(self.root).as_posix()
            if key.startswith(Prefix):
                contents.append({"Key": key, "Size": path.stat().st_size})
        yield {"Contents": contents}


class _DirectoryS3Mover:
    """``download`` reads from, and ``upload`` writes into, a directory tree."""

    def __init__(self, root: Path) -> None:
        self.root = Path(root)
        self.uploads: list[tuple[Path, str]] = []

    def download(self, remote_path: str, local_path: str, logger: Any = None, **kwargs: Any) -> None:
        del logger, kwargs
        key = remote_path.split("/", 3)[3]
        destination = Path(local_path)
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(self.root / key, destination)

    def upload(self, local_path: Any, remote_path: str, logger: Any = None, **kwargs: Any) -> None:
        del logger, kwargs
        source = Path(local_path)
        self.uploads.append((source, remote_path))
        key = remote_path.split("/", 3)[3]
        destination = self.root / key
        destination.parent.mkdir(parents=True, exist_ok=True)
        if source.is_dir():
            shutil.copytree(source, destination, dirs_exist_ok=True)
        else:
            shutil.copy2(source, destination)


def _runner(backup_root: Path, tmp_path: Path, **kwargs: Any) -> rr.S3BackupAnalysisRunner:
    mover = kwargs.pop("s3_mover", None) or _DirectoryS3Mover(backup_root)
    return rr.S3BackupAnalysisRunner(
        s3_backup_url=BACKUP_URL,
        output_root=tmp_path / "rerun",
        spec=kwargs.pop("spec", AnalysisSpec.ligand_rmsd()),
        s3_client=_DirectoryS3Client(backup_root),
        s3_mover=mover,
        s3_analysis_mover=kwargs.pop("s3_analysis_mover", mover),
        **kwargs,
    )


# ---------------------------------------------------------------------------
# Index / plan / fetch, against the real fixture
# ---------------------------------------------------------------------------


def test_the_synthetic_backup_indexes_into_one_group(synthetic_backup: Path, tmp_path: Path) -> None:
    runner = _runner(synthetic_backup, tmp_path)
    group = runner.index().only_group()
    assert group.name == GROUP_NAME
    assert group.trials == [(1, "complex"), (2, "complex")]
    resolved = group.resolve_flow_name()
    assert (resolved.name, resolved.source) == (FLOW_NAME, "script_object")


def test_a_rem_only_plan_fetches_no_trajectory(synthetic_backup: Path, tmp_path: Path) -> None:
    runner = _runner(synthetic_backup, tmp_path, spec=AnalysisSpec.rem(), need_trajectories=False)
    plan = runner.plan()[GROUP_NAME]
    assert plan
    assert not any(item.key.endswith(".nc") for item in plan)


def test_fetch_stages_a_pipeline_shaped_tree(synthetic_backup: Path, tmp_path: Path) -> None:
    runner = _runner(synthetic_backup, tmp_path)
    staged = runner.fetch()[GROUP_NAME]

    assert staged.sysname == SYSNAME
    assert sorted(p.name for p in staged.cwd.iterdir()) == [TRIALS_DIRNAME, SYSNAME]
    assert staged.artifact_map_path.is_file()
    assert (staged.system_dir / SEED_DIRNAME).is_dir()
    assert [t.node_id for t in staged.trials] == [
        f"t1_complex_{FLOW_NAME}",
        f"t2_complex_{FLOW_NAME}",
    ]
    # The remlog arrives decompressed, or `Remlog` could never accept it.
    for trial in staged.trials:
        assert (trial.directory / f"remd_{SYSNAME}.log").is_file()
        assert not list(trial.directory.glob("*.tar.zst"))
        assert trial.payload.trajectory_lambdas == ENDPOINT_LAMBDAS


def test_an_intermediate_lambda_is_refused_against_the_real_windows(synthetic_backup: Path, tmp_path: Path) -> None:
    """The fixture's full run had four windows; only two were ever backed up."""
    runner = _runner(synthetic_backup, tmp_path, states=(0.15,))
    with pytest.raises(ValueError, match="0.00000, 0.20000"):
        runner.fetch()


# ---------------------------------------------------------------------------
# The whole thing, with a real Pipeline
# ---------------------------------------------------------------------------


def test_the_runner_launches_a_real_pipeline_and_publishes(synthetic_backup: Path, tmp_path: Path) -> None:
    """One pipeline, one collector, one reporter, spanning both trials."""
    mover = _DirectoryS3Mover(synthetic_backup)
    runner = _runner(
        synthetic_backup,
        tmp_path,
        s3_mover=mover,
        s3_analysis_mover=mover,
        s3_analysis_url=ANALYSIS_URL,
        states=("first", "last"),
    )
    (result,) = runner.run()

    assert result.launched is True
    assert result.group_name == GROUP_NAME
    assert result.unique_hash == UNIQUE_HASH
    assert result.date_str == DATE
    assert result.analysis_url == f"{ANALYSIS_URL}/rerun"
    assert result.trials == [(1, "complex"), (2, "complex")]

    # Exactly one collector and one reporter, across every trial and window.
    assert result.node_ids.count("scope_trial_collect") == 1
    assert result.node_ids.count("scope_trial_report") == 1

    # And the published keys carry the SOURCE run group, not today's date.
    remote_paths = [remote for _local, remote in mover.uploads]
    assert remote_paths, "nothing was uploaded"
    group_prefix = f"{ANALYSIS_URL}/rerun/{GROUP_NAME}/"
    assert all(remote.startswith(group_prefix) for remote in remote_paths), remote_paths
    assert any(f"scope_trial_collect-{GROUP_NAME}" in remote for remote in remote_paths)


def test_no_trajectory_is_ever_uploaded(synthetic_backup: Path, tmp_path: Path) -> None:
    """``ScopeS3AnalysisBackup``'s two guards, exercised over real ``.nc`` files."""
    mover = _DirectoryS3Mover(synthetic_backup)
    runner = _runner(
        synthetic_backup,
        tmp_path,
        s3_mover=mover,
        s3_analysis_mover=mover,
        s3_analysis_url=ANALYSIS_URL,
        states=("first",),
    )
    runner.run()

    for local, remote in mover.uploads:
        assert not remote.endswith((".nc", ".dcd", ".rst7", ".parm7"))
        if local.is_dir():
            for staged in local.rglob("*"):
                assert staged.suffix.lower() not in (".nc", ".dcd", ".rst7", ".parm7"), staged


def test_the_captured_script_object_is_ours_and_is_valid_python(synthetic_backup: Path, tmp_path: Path) -> None:
    """Without the override, ``infer_invocation_script`` publishes an amberscope
    source file as "the invocation script"."""
    mover = _DirectoryS3Mover(synthetic_backup)
    runner = _runner(
        synthetic_backup,
        tmp_path,
        s3_mover=mover,
        s3_analysis_mover=mover,
        s3_analysis_url=ANALYSIS_URL,
        states=("first",),
    )
    runner.run()

    scripts = [remote for _local, remote in mover.uploads if remote.endswith(".py")]
    assert len(scripts) == 1, scripts
    key = scripts[0].split("/", 3)[3]
    assert Path(key).name == f"scopererun-scope_s3_analysis-{GROUP_NAME}.py"

    text = (synthetic_backup / key).read_text(encoding="utf-8")
    compile(text, "scopererun.py", "exec")
    assert BACKUP_URL in text
    assert GROUP_NAME in text
    assert FLOW_NAME in text


def test_a_second_run_into_the_same_destination_is_refused(synthetic_backup: Path, tmp_path: Path) -> None:
    """The pre-flight guard, over objects a first run really put there."""
    mover = _DirectoryS3Mover(synthetic_backup)
    _runner(
        synthetic_backup,
        tmp_path,
        s3_mover=mover,
        s3_analysis_mover=mover,
        s3_analysis_url=ANALYSIS_URL,
        states=("first",),
    ).run()

    second = _runner(
        synthetic_backup,
        tmp_path / "again",
        s3_mover=_DirectoryS3Mover(synthetic_backup),
        s3_analysis_url=ANALYSIS_URL,
        states=("first",),
    )
    with pytest.raises(rr.RerunDestinationExistsError, match="already holds"):
        second.run()


def test_the_analysis_outputs_land_on_disk(synthetic_backup: Path, tmp_path: Path) -> None:
    """The point of the whole exercise: real analysis over an archived trajectory."""
    runner = _runner(synthetic_backup, tmp_path, states=("first",))
    (result,) = runner.run()

    summaries = sorted(result.cwd.rglob("scope-trial-summary_*.csv"))
    assert summaries, f"no trial summary under {result.cwd}"
    header = summaries[0].read_text(encoding="utf-8").splitlines()[0]
    assert header == "env,trial,stage,lambda,metric,frame,time_ps,value"

    rows = summaries[0].read_text(encoding="utf-8").splitlines()[1:]
    assert rows, "the collector produced no observations"
    trials_seen = {row.split(",")[1] for row in rows}
    assert trials_seen == {"1", "2"}, "one collector must span both archived trials"


def test_two_labeled_ligands_produce_distinct_metrics_and_dat_files(synthetic_backup: Path, tmp_path: Path) -> None:
    """Proves labels traverse the whole path to the filesystem (ATTMOS/amberscope#28).

    The fixture is ABFE and carries one real ligand (``resname LIG``), not a
    dual-topology RBFE edge with distinct ``L01``/``L02`` residues -- amberscope
    owns no such fixture, and none may be created under any repository's
    ``tests/data/integration/**`` (``codebase-docs/testing.md``). Pointing two
    *labeled* ``LigandTarget``s at that same real ligand still exercises exactly
    what this test is for: that ``lig1``/``lig2`` reach the summary CSV's
    ``metric`` column and the per-trial ``.dat`` filenames as two genuinely
    distinct, labeled series -- not that RBFE's own dual-topology geometry is
    correctly resolved (``tests/flows/test_rerun_key_equivalence.py`` covers the
    node-id side of that with a real ``FlowRBFEOptProduction``).
    """
    ligands = (
        LigandTarget(label="lig1", selection="resname LIG"),
        LigandTarget(label="lig2", selection="resname LIG"),
    )
    runner = _runner(
        synthetic_backup,
        tmp_path,
        spec=AnalysisSpec.ligand_rmsd(),
        states=("first",),
        ligands=ligands,
    )
    (result,) = runner.run()

    summaries = sorted(result.cwd.rglob("scope-trial-summary_*.csv"))
    assert summaries, f"no trial summary under {result.cwd}"
    rows = summaries[0].read_text(encoding="utf-8").splitlines()[1:]
    assert rows, "the collector produced no observations"

    header = summaries[0].read_text(encoding="utf-8").splitlines()[0].split(",")
    metric_col = header.index("metric")
    metrics_seen = {row.split(",")[metric_col] for row in rows}
    assert "ligand-rmsd@lig1" in metrics_seen
    assert "ligand-rmsd@lig2" in metrics_seen

    dat_files = {p.name for p in result.cwd.rglob("ligand-rmsd@*.dat")}
    assert any(name.startswith("ligand-rmsd@lig1") for name in dat_files), dat_files
    assert any(name.startswith("ligand-rmsd@lig2") for name in dat_files), dat_files
