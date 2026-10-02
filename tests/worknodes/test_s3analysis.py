"""Unit tests for :class:`amberscope.worknodes.s3analysis.ScopeS3AnalysisBackup`.

``S3Mover`` is replaced by a recording fake, so these tests need no boto3
credentials and touch no network -- they run in the default (non-integration)
pytest sequence, following the pattern in
``amberstudio/tests/worknodes/test_s3backup.py``.

The load-bearing assertions are the two trajectory guards:

* no uploaded key, and no staged file, ever ends in ``.nc``;
* a ``.nc`` nested inside an allow-listed artifact's ``states`` dict is excluded
  too -- the case the ``artifact_types`` allow-list alone would miss, because
  ``S3Backup._extract_paths`` walks ``states`` recursively.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Optional

import pytest

from amberstudio.artifacts import ArtifactContainer, ComplexProteinLigandTrajectoryNC
from amberstudio.artifacts.analysis import LigandRMSDDataFile, ProteinLigandHBondCSVFile

from amberscope.artifacts.analysis import __all__ as _SCOPE_ANALYSIS_ALL
from amberscope.worknodes.s3analysis import (
    AMBERSTUDIO_ANALYSIS_ARTIFACT_TYPES,
    DEFAULT_ANALYSIS_ARTIFACT_TYPES,
    DEFAULT_EXCLUDE_SUFFIXES,
    HAS_S3_SUPPORT,
    SCOPE_ANALYSIS_ARTIFACT_TYPES,
    BaseScopeS3AnalysisBackup,
    ScopeRerunS3AnalysisBackup,
    ScopeS3AnalysisBackup,
    build_s3_analysis_node,
)

from tests._s3_fakes import filter_keys, keys_from_uploads

pytestmark = pytest.mark.skipif(
    not HAS_S3_SUPPORT,
    reason="amberstudio S3Backup is unavailable (boto3/zstandard not installed)",
)

_S3_URL = "s3://test-bucket/analysis/run1"
_BUCKET = "test-bucket"
_PREFIX = "analysis/run1"
_UNIQUE_HASH = 7
_SYSNAME = "sys"
_NODE_ID = "upstream"
_S3_NODE_ID = "s3a"
_DATE = "2026-08-04"


class _FakeMover:
    """Records ``upload`` calls instead of touching S3.

    ``existing`` seeds the keys ``list_keys`` reports as already in the bucket, as an
    earlier run would have left them; ``probes`` records every ``list_keys`` call so a
    test can tell whether the skip probe ran at all.
    """

    def __init__(self, existing: Optional[list[str]] = None) -> None:
        self.calls: list[tuple[Any, str]] = []
        self.existing: list[str] = list(existing or [])
        self.probes: list[str] = []

    def upload(self, local_path: Any, remote_path: str, logger: Any = None, **kwargs: Any) -> None:
        self.calls.append((local_path, remote_path))

    def list_keys(self, remote_prefix: Any, logger: Any = None) -> list[str]:
        """``S3Mover.list_keys``: what the recorded uploads put under the prefix."""
        del logger
        self.probes.append(str(remote_prefix))
        return filter_keys(self.existing + keys_from_uploads(self.calls), remote_prefix)


def _build_node(work_dir: Path, **kwargs: Any) -> Any:
    """Construct a node wired to a fake mover and a deterministic date/hash."""
    node = ScopeS3AnalysisBackup(
        _S3_NODE_ID,
        s3_url=_S3_URL,
        unique_hash=_UNIQUE_HASH,
        logger=False,
        **kwargs,
    )
    node.work_dir = work_dir
    node._current_date_str = lambda: _DATE  # type: ignore[method-assign]
    node._s3_mover = _FakeMover()
    node.set_creation_script(script_path=None, script_name="pipeline.py", script_text="print('hi')\n")
    return node


def _write(path: Path, text: str = "data\n") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _write_nc(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"\x00\x01CDF-BINARY\xff")
    return path


def _staged_files(node: Any) -> list[Path]:
    """Every file that was actually staged for upload under ``work_dir``."""
    return sorted(p for p in Path(node.work_dir).rglob("*") if p.is_file())


# ---------------------------------------------------------------------------
# Defaults
# ---------------------------------------------------------------------------


def test_default_allow_list_covers_every_amberscope_analysis_artifact() -> None:
    """The allow-list is sourced from ``amberscope.artifacts.analysis.__all__``."""
    assert {cls.__name__ for cls in SCOPE_ANALYSIS_ARTIFACT_TYPES} == set(_SCOPE_ANALYSIS_ALL)


def test_default_allow_list_includes_amberstudio_rmsd_rmsf_hbond_outputs() -> None:
    """amberstudio's RMSD / RMSF / HBond CSV + dat outputs are uploaded too."""
    assert {cls.__name__ for cls in AMBERSTUDIO_ANALYSIS_ARTIFACT_TYPES} == {
        "LigandRMSDDataFile",
        "LigandRMSDBlockSummaryCSVFile",
        "ProteinRMSDDataFile",
        "ProteinRMSDBlockSummaryCSVFile",
        "BindingSiteRMSDDataFile",
        "BindingSiteRMSDBlockSummaryCSVFile",
        "BindingSiteRMSFCSVFile",
        "BindingSiteRMSFBlockSummaryCSVFile",
        "ProteinLigandHBondCSVFile",
        "ProteinLigandHBondBlockSummaryCSVFile",
    }
    assert DEFAULT_ANALYSIS_ARTIFACT_TYPES == SCOPE_ANALYSIS_ARTIFACT_TYPES + AMBERSTUDIO_ANALYSIS_ARTIFACT_TYPES


def test_default_exclude_suffixes(tmp_path: Path) -> None:
    """Trajectory / restart / topology suffixes are never uploaded."""
    assert DEFAULT_EXCLUDE_SUFFIXES == (".nc", ".dcd", ".rst7", ".parm7")
    node = _build_node(tmp_path / "work")
    assert node.exclude_suffixes == (".nc", ".dcd", ".rst7", ".parm7")


def test_class_name_is_new_so_the_registry_does_not_collide() -> None:
    """A duplicate ``S3Backup`` name would crash ``WorkNodeRegistryMeta`` at import."""
    assert ScopeS3AnalysisBackup.__name__ == "ScopeS3AnalysisBackup"


def test_it_extends_the_base_uploader_not_the_concrete_one() -> None:
    """``WorkNodeRegistryMeta`` rejects inheriting from a concrete WorkNode.

    "A WorkNode may only extend a ``Base*`` WorkNode. Concrete WorkNodes are leaves."
    Subclassing ``S3Backup`` therefore raises ``WorkNodeError`` at *import* -- which took
    amberscope's whole suite down to 17 collection errors when that guard landed. The
    supported extension point is ``BaseS3Backup``, which carries the implementation.

    Asserted by *membership*, not by MRO position: ``BaseScopeS3AnalysisBackup`` now
    sits between this class and ``BaseS3Backup`` so that
    ``ScopeRerunS3AnalysisBackup`` can pin the backup date, and a position-sensitive
    assertion would have to be re-tuned every time that middle layer moves.
    """
    mro_names = {base.__name__ for base in ScopeS3AnalysisBackup.__mro__}
    assert "BaseS3Backup" in mro_names
    assert "S3Backup" not in mro_names


def test_the_decorator_is_applied_here_not_inherited() -> None:
    """``BaseS3Backup`` is undecorated, so this class must decorate itself.

    ``@worknodehelper`` captures ``run``/``_run`` off the class it decorates; a subclass
    that inherited a decorated ``run`` would silently execute the base's ``_run``. Same
    rule as ``BaseEdgeBuilder``. Without the decoration the node loses its declared
    input/output artifact types and its ``file_exists`` handling.
    """
    from amberstudio.worknodes import BaseFunnelWorkNode
    from amberstudio.worknodes.s3backup import BaseS3Backup

    # The base is undecorated, so its `run` is still the raw one it inherits.
    assert BaseS3Backup.run is BaseFunnelWorkNode.run
    # This class is decorated, so its `run` is the wrapper, not the raw one.
    assert ScopeS3AnalysisBackup.run is not BaseS3Backup.run


# ---------------------------------------------------------------------------
# Uploading
# ---------------------------------------------------------------------------


def _run_mixed(tmp_path: Path, **kwargs: Any) -> tuple[Any, _FakeMover, Path, Path]:
    """Feed one analysis CSV, one analysis ``.dat`` and one raw trajectory."""
    work_dir = tmp_path / "work"
    work_dir.mkdir()

    csv_path = _write(tmp_path / f"{ProteinLigandHBondCSVFile.prefix}_sys.csv", "frame,value\n0,1\n")
    dat_path = _write(tmp_path / f"{LigandRMSDDataFile.prefix}_sys.dat", "# frame value\n0 0.1\n")
    nc_path = _write_nc(tmp_path / f"{ComplexProteinLigandTrajectoryNC.prefix}_traj.nc")

    node = _build_node(work_dir, **kwargs)
    node.input_artifacts = {
        _NODE_ID: ArtifactContainer(
            _NODE_ID,
            [
                ProteinLigandHBondCSVFile(csv_path),
                LigandRMSDDataFile(dat_path),
                ComplexProteinLigandTrajectoryNC(nc_path),
            ],
        ),
    }
    node._run(cwd=tmp_path, sysname=_SYSNAME)
    return node, node._s3_mover, work_dir, nc_path


def test_analysis_artifacts_are_uploaded(tmp_path: Path) -> None:
    """The CSV and dat outputs are staged (as ``.tar.zst``) and uploaded."""
    node, fake, work_dir, _nc = _run_mixed(tmp_path)

    assert fake.calls, "no upload was recorded"
    staged_names = {p.name for p in _staged_files(node)}
    assert f"{ProteinLigandHBondCSVFile.prefix}_sys.csv.tar.zst" in staged_names
    assert f"{LigandRMSDDataFile.prefix}_sys.dat.tar.zst" in staged_names


def test_no_uploaded_key_ends_in_nc(tmp_path: Path) -> None:
    """Hard requirement: nothing ending in ``.nc`` is ever uploaded or staged."""
    node, fake, work_dir, _nc = _run_mixed(tmp_path)

    remote_keys = [remote for _local, remote in fake.calls]
    assert remote_keys
    for remote in remote_keys:
        assert not remote.endswith(".nc"), remote
    for local, _remote in fake.calls:
        assert not str(local).endswith(".nc"), local
    # Nothing under the staged tree carries an excluded suffix either.
    for staged in _staged_files(node):
        assert staged.suffix.lower() not in DEFAULT_EXCLUDE_SUFFIXES, staged


def test_trajectory_artifact_is_dropped_by_the_allow_list(tmp_path: Path) -> None:
    """``ComplexProteinLigandTrajectoryNC`` is not in ``artifact_types``."""
    node, _fake, _work_dir, nc_path = _run_mixed(tmp_path)

    collected = {path for _node_id, path in node._collect_artifact_filepaths()}
    assert nc_path.resolve() not in collected


def test_nc_reaching_the_node_via_artifact_types_is_still_excluded(tmp_path: Path) -> None:
    """Widening ``artifact_types`` does not defeat the suffix guard."""
    node, fake, _work_dir, nc_path = _run_mixed(
        tmp_path,
        artifact_types=DEFAULT_ANALYSIS_ARTIFACT_TYPES + (ComplexProteinLigandTrajectoryNC,),
    )

    collected = {path for _node_id, path in node._collect_artifact_filepaths()}
    assert nc_path.resolve() not in collected
    for staged in _staged_files(node):
        assert staged.suffix.lower() != ".nc", staged
    for local, remote in fake.calls:
        assert not str(local).endswith(".nc")
        assert not remote.endswith(".nc")


def test_nc_nested_in_a_states_dict_on_an_analysis_artifact_is_excluded(tmp_path: Path) -> None:
    """The case the allow-list alone would miss.

    ``S3Backup._extract_paths`` walks ``states`` recursively, so a trajectory hung
    off an otherwise allow-listed analysis artifact reaches ``_plan_entries``. The
    suffix guard is what keeps it out.
    """
    work_dir = tmp_path / "work"
    work_dir.mkdir()

    csv_path = _write(tmp_path / f"{ProteinLigandHBondCSVFile.prefix}_sys.csv", "frame,value\n0,1\n")
    nested_nc = _write_nc(tmp_path / "states" / "lambda_0.0000.nc")

    artifact = ProteinLigandHBondCSVFile(csv_path)
    # An allow-listed artifact that nonetheless carries a trajectory path.
    artifact.states = {"0.0000": nested_nc, "1.0000": [nested_nc]}

    node = _build_node(work_dir)
    node.input_artifacts = {_NODE_ID: ArtifactContainer(_NODE_ID, [artifact])}

    # Proof that the allow-list alone is insufficient: the base-class collector,
    # which applies ``artifact_types`` but no suffix guard, does pick the .nc up.
    # Named explicitly rather than via ``super(type(node), node)``: amberscope now
    # inserts ``BaseScopeS3AnalysisBackup`` -- which carries the suffix guard -- between
    # the leaf and ``BaseS3Backup``, so the one-step ``super()`` no longer reaches the
    # unguarded implementation this assertion is about.
    from amberstudio.worknodes.s3backup import BaseS3Backup

    base_collected = {path for _node_id, path in BaseS3Backup._collect_artifact_filepaths(node)}
    assert nested_nc.resolve() in base_collected

    node._run(cwd=tmp_path, sysname=_SYSNAME)

    collected = {path for _node_id, path in node._collect_artifact_filepaths()}
    assert nested_nc.resolve() not in collected
    for staged in _staged_files(node):
        assert staged.suffix.lower() != ".nc", staged
    for local, remote in node._s3_mover.calls:
        assert not str(local).endswith(".nc")
        assert not remote.endswith(".nc")
    # The allow-listed CSV still made it through.
    assert any(p.name.endswith(".csv.tar.zst") for p in _staged_files(node))


def test_s3_key_layout(tmp_path: Path) -> None:
    """Keys are ``s3://bucket/prefix/<sys>-<hash>-<date>/<entry>``."""
    node, fake, _work_dir, _nc = _run_mixed(tmp_path)

    system_backup_name = f"{_SYSNAME}-{_UNIQUE_HASH}-{_DATE}"
    for name, remote in zip(node.last_backup_names, node.last_remote_paths):
        assert remote == f"s3://{_BUCKET}/{_PREFIX}/{system_backup_name}/{name}"
    assert f"{_NODE_ID}-{system_backup_name}" in node.last_backup_names
    assert any(name.startswith(f"pipeline-{_S3_NODE_ID}-{_SYSNAME}-") for name in node.last_backup_names)
    assert {remote for _local, remote in fake.calls} == set(node.last_remote_paths)


def test_artifacts_pass_through_unchanged(tmp_path: Path) -> None:
    """It is a side-effect node: outputs are the merged inputs, trajectory included."""
    node, _fake, _work_dir, _nc = _run_mixed(tmp_path)

    output = node.output_artifacts
    assert output is not None
    assert sorted(art.filepath.name for art in output) == sorted(
        art.filepath.name for art in node.input_artifacts[_NODE_ID]
    )
    assert any(art.filepath.suffix == ".nc" for art in output)


def test_exclude_suffixes_is_overridable_and_case_insensitive(tmp_path: Path) -> None:
    """A caller may widen the guard; matching ignores letter case."""
    work_dir = tmp_path / "work"
    work_dir.mkdir()
    csv_path = _write(tmp_path / f"{ProteinLigandHBondCSVFile.prefix}_sys.csv", "frame,value\n0,1\n")

    node = _build_node(work_dir, exclude_suffixes=(".CSV",))
    assert node.exclude_suffixes == (".csv",)
    node.input_artifacts = {_NODE_ID: ArtifactContainer(_NODE_ID, [ProteinLigandHBondCSVFile(csv_path)])}
    node._run(cwd=tmp_path, sysname=_SYSNAME)

    assert all(not p.name.startswith(ProteinLigandHBondCSVFile.prefix) for p in _staged_files(node))


# ---------------------------------------------------------------------------
# The Base/leaf split and the pinned-date rerun leaf
# ---------------------------------------------------------------------------


def test_every_concrete_leaf_carries_its_own_decorator() -> None:
    """``@worknodehelper`` captures ``run``/``_run`` off the class it decorates.

    A leaf that inherited a decorated ``run`` would execute the *base's* ``_run``, so
    the decorator is applied to each leaf and never to the shared implementation.
    """
    from amberstudio.worknodes import BaseFunnelWorkNode

    assert BaseScopeS3AnalysisBackup.run is BaseFunnelWorkNode.run
    for leaf in (ScopeS3AnalysisBackup, ScopeRerunS3AnalysisBackup):
        assert leaf.run is not BaseFunnelWorkNode.run
        assert "run" in vars(leaf), f"{leaf.__name__} must carry its own decorated run"


def test_both_leaves_share_the_one_implementation() -> None:
    assert ScopeS3AnalysisBackup.__bases__ == (BaseScopeS3AnalysisBackup,)
    assert ScopeRerunS3AnalysisBackup.__bases__ == (BaseScopeS3AnalysisBackup,)


def test_the_live_leaf_is_unchanged_by_the_split(tmp_path: Path) -> None:
    """The split must not move any behaviour off ``ScopeS3AnalysisBackup``."""
    node = _build_node(tmp_path / "work")
    assert node.exclude_suffixes == DEFAULT_EXCLUDE_SUFFIXES
    assert node.artifact_types == DEFAULT_ANALYSIS_ARTIFACT_TYPES


def _build_rerun_node(work_dir: Path, **kwargs: Any) -> Any:
    node = ScopeRerunS3AnalysisBackup(
        _S3_NODE_ID,
        s3_url=_S3_URL,
        unique_hash=_UNIQUE_HASH,
        logger=False,
        **kwargs,
    )
    node.work_dir = work_dir
    node._s3_mover = _FakeMover()
    node.set_creation_script(script_path=None, script_name="scopererun.py", script_text="# rerun\n")
    return node


def test_the_rerun_leaf_pins_the_backup_date(tmp_path: Path) -> None:
    """Half-pinning is worse than not pinning.

    ``<sys>-<hash>-<today>`` against a backup group of ``<sys>-<hash>-<then>`` shares
    the hash but is a different group, so any consumer keying on the whole group
    string breaks.
    """
    work_dir = tmp_path / "work"
    work_dir.mkdir()
    node = _build_rerun_node(work_dir, date_str="2026-06-30")
    csv_path = _write(tmp_path / f"{ProteinLigandHBondCSVFile.prefix}_sys.csv", "frame,value\n0,1\n")
    node.input_artifacts = {_NODE_ID: ArtifactContainer(_NODE_ID, [ProteinLigandHBondCSVFile(csv_path)])}

    node._run(cwd=tmp_path, sysname=_SYSNAME)

    group = f"{_SYSNAME}-{_UNIQUE_HASH}-2026-06-30"
    assert all(remote.startswith(f"s3://{_BUCKET}/{_PREFIX}/{group}/") for _local, remote in node._s3_mover.calls)
    assert f"{_NODE_ID}-{group}" in node.last_backup_names


def test_the_rerun_leaf_falls_back_to_today_when_unpinned(tmp_path: Path) -> None:
    from datetime import datetime, timezone

    node = _build_rerun_node(tmp_path / "work")
    assert node.date_str is None
    assert node._current_date_str() == datetime.now(timezone.utc).strftime("%Y-%m-%d")


def test_the_key_grammar_is_byte_identical_across_the_two_leaves(tmp_path: Path) -> None:
    """``_build_backup_name`` / ``_build_system_backup_name`` are deliberately not
    overridden -- they are called with every argument explicit, so leaving them alone
    is what keeps a rerun's keys equal to a live run's."""
    live = _build_node(tmp_path / "live")
    rerun = _build_rerun_node(tmp_path / "rerun", date_str=_DATE)
    assert live._build_backup_name(_SYSNAME, _NODE_ID, _UNIQUE_HASH, _DATE) == rerun._build_backup_name(
        _SYSNAME, _NODE_ID, _UNIQUE_HASH, _DATE
    )
    assert live._build_system_backup_name(_SYSNAME, _UNIQUE_HASH, _DATE) == rerun._build_system_backup_name(
        _SYSNAME, _UNIQUE_HASH, _DATE
    )


def test_the_pinned_date_is_a_plain_string_so_the_node_stays_picklable(tmp_path: Path) -> None:
    """The regression guard against "simplify" ``date_str`` back into a callable.

    ``BaseS3Backup.__getstate__`` copies ``self.__dict__`` verbatim, so a lambda here
    -- which works fine in a test that never pickles -- raises at the first checkpoint
    write, at the end of a long free-energy run.
    """
    import pickle

    node = ScopeRerunS3AnalysisBackup(_S3_NODE_ID, s3_url=_S3_URL, logger=False, date_str=_DATE)
    assert isinstance(node.date_str, str)
    assert not callable(node.date_str)
    restored = pickle.loads(pickle.dumps(node))
    assert restored.date_str == _DATE
    assert restored._current_date_str() == _DATE


def test_the_unique_hash_survives_pipeline_attachment(tmp_path: Path) -> None:
    """``_run`` only generates a hash on the ``is None`` branch (K8)."""
    node = _build_rerun_node(tmp_path / "work", date_str=_DATE)
    node.runhash = "ffffffff"
    csv_path = _write(tmp_path / f"{ProteinLigandHBondCSVFile.prefix}_sys.csv", "frame,value\n0,1\n")
    node.input_artifacts = {_NODE_ID: ArtifactContainer(_NODE_ID, [ProteinLigandHBondCSVFile(csv_path)])}
    node._run(cwd=tmp_path, sysname=_SYSNAME)
    assert node.unique_hash == _UNIQUE_HASH
    assert all(f"-{_UNIQUE_HASH}-" in remote for _local, remote in node._s3_mover.calls)


def test_build_s3_analysis_node_selects_the_leaf(tmp_path: Path) -> None:
    assert build_s3_analysis_node(None, wnid="x", flow_name="f") is None
    default = build_s3_analysis_node(_S3_URL, wnid="x", flow_name="f", logger=False)
    assert type(default) is ScopeS3AnalysisBackup
    rerun = build_s3_analysis_node(
        _S3_URL,
        wnid="x",
        flow_name="f",
        node_cls=ScopeRerunS3AnalysisBackup,
        date_str=_DATE,
        unique_hash=_UNIQUE_HASH,
        logger=False,
    )
    assert type(rerun) is ScopeRerunS3AnalysisBackup
    assert rerun._current_date_str() == _DATE
    assert rerun.unique_hash == _UNIQUE_HASH


# ---------------------------------------------------------------------------
# ``skippable`` is pinned False (amberstudio 574c362)
# ---------------------------------------------------------------------------
#
# A skippable ``BaseS3Backup`` probes ``S3Mover.list_keys`` and drops every planned entry
# whose node id + filenames already exist for the sysname from *any* earlier run, hash
# and date ignored.  ``worknodehelper``'s run wrapper fills a ``None`` attribute from the
# scheduler's ``skippable`` run kwarg (``skip_completed_nodes``, default True), so an
# unpinned analysis uploader silently uploaded nothing on every rerun.

_HAS_SKIP_PROBE = HAS_S3_SUPPORT and hasattr(
    __import__("amberstudio.worknodes.s3backup", fromlist=["BaseS3Backup"]).BaseS3Backup,
    "_existing_remote_entries",
)
_requires_skip_probe = pytest.mark.skipif(
    not _HAS_SKIP_PROBE, reason="the installed amberstudio BaseS3Backup has no remote-existence probe"
)


def test_both_leaves_default_to_not_skippable() -> None:
    assert ScopeS3AnalysisBackup(_S3_NODE_ID, s3_url=_S3_URL, logger=False).skippable is False
    assert ScopeRerunS3AnalysisBackup(_S3_NODE_ID, s3_url=_S3_URL, logger=False).skippable is False


def test_build_s3_analysis_node_defaults_to_not_skippable() -> None:
    default = build_s3_analysis_node(_S3_URL, wnid="x", flow_name="f", logger=False)
    rerun = build_s3_analysis_node(
        _S3_URL, wnid="y", flow_name="f", node_cls=ScopeRerunS3AnalysisBackup, date_str=_DATE, logger=False
    )
    assert default.skippable is False
    assert rerun.skippable is False


def test_an_explicit_opt_in_is_preserved() -> None:
    assert ScopeS3AnalysisBackup(_S3_NODE_ID, s3_url=_S3_URL, logger=False, skippable=True).skippable is True
    node = build_s3_analysis_node(
        _S3_URL, wnid="x", flow_name="f", node_cls=ScopeRerunS3AnalysisBackup, skippable=True, logger=False
    )
    assert node.skippable is True


def test_an_explicit_none_does_not_reopen_the_scheduler_fill() -> None:
    assert ScopeS3AnalysisBackup(_S3_NODE_ID, s3_url=_S3_URL, logger=False, skippable=None).skippable is False


def _previous_run_keys(tmp_path: Path) -> tuple[list[str], Path]:
    """Upload one analysis CSV once and return the keys it left in the fake bucket."""
    first = tmp_path / "first"
    first.mkdir()
    csv_path = _write(tmp_path / f"{ProteinLigandHBondCSVFile.prefix}_sys.csv", "frame,value\n0,1\n")
    node = _build_node(first / "work")
    (first / "work").mkdir()
    node.input_artifacts = {_NODE_ID: ArtifactContainer(_NODE_ID, [ProteinLigandHBondCSVFile(csv_path)])}
    node._run(cwd=first, sysname=_SYSNAME)
    keys = keys_from_uploads(node._s3_mover.calls)
    assert any(f"/{_NODE_ID}-{_SYSNAME}-" in key for key in keys), keys
    return keys, csv_path


def _run_decorated(tmp_path: Path, csv_path: Path, existing: list[str], **node_kwargs: Any) -> _FakeMover:
    """Drive the *decorated* ``run`` with ``skippable=True``, exactly as the scheduler does."""
    from amberstudio.artifacts import SystemArtifacts

    cwd = tmp_path / "second"
    cwd.mkdir()
    # The run wrapper sets up the node logger itself and rejects ``logger=False``.
    node = ScopeS3AnalysisBackup(
        _S3_NODE_ID,
        s3_url=_S3_URL,
        unique_hash=_UNIQUE_HASH,
        logger=logging.getLogger("test_s3analysis"),
        **node_kwargs,
    )
    node._current_date_str = lambda: _DATE  # type: ignore[method-assign]
    node.set_creation_script(script_path=None, script_name="pipeline.py", script_text="print('hi')\n")
    mover = _FakeMover(existing=existing)
    node._s3_mover = mover
    inputs = SystemArtifacts(
        _id=_SYSNAME,
        data={_NODE_ID: ArtifactContainer(_NODE_ID, [ProteinLigandHBondCSVFile(csv_path)])},
    )
    node.run(inputs, cwd=cwd, sysname=_SYSNAME, skippable=True)
    return mover


def _entry_uploads(mover: _FakeMover) -> list[str]:
    return [remote for _local, remote in mover.calls if f"/{_NODE_ID}-{_SYSNAME}-" in remote]


@_requires_skip_probe
def test_the_default_node_uploads_even_when_the_scheduler_says_skippable(tmp_path: Path) -> None:
    """Every planned entry already in S3 + ``skippable=True`` in the run kwargs: still uploads."""
    existing, csv_path = _previous_run_keys(tmp_path)

    mover = _run_decorated(tmp_path, csv_path, existing)

    assert mover.probes == [], "a non-skippable uploader must never probe S3"
    assert _entry_uploads(mover), f"the analysis entry was not uploaded: {mover.calls}"


@_requires_skip_probe
def test_an_opted_in_node_skips_what_s3_already_holds(tmp_path: Path) -> None:
    """The opt-in still works: the same setup with ``skippable=True`` on the node uploads nothing."""
    existing, csv_path = _previous_run_keys(tmp_path)

    mover = _run_decorated(tmp_path, csv_path, existing, skippable=True)

    assert mover.probes, "an opted-in uploader must probe S3"
    assert _entry_uploads(mover) == []
