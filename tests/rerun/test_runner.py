"""The runner: four stages, three overwrite layers, and the captured script."""

from __future__ import annotations

import logging
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Optional

import pytest

from amberstudio.primitives import PipelineRunError
from amberstudio.worknodes import WorkNodeStatus

from amberscope.injection.inject import dual_topology_ligands
from amberscope.injection.spec import AnalysisSpec, LigandTarget
from amberscope.rerun import runner as rr
from amberscope.rerun.fetch import IncompleteDownloadError
from amberscope.rerun.keys import UnknownBackupLayoutError
from amberscope.rerun.ligands import check_leg_ligand_scope
from amberscope.rerun.stage import TRIALS_DIRNAME

from tests._s3_fakes import filter_keys, keys_from_uploads
from amberscope.worknodes.s3analysis import ScopeRerunS3AnalysisBackup

from tests.rerun._backup_harness import (
    BUCKET,
    DATE,
    FLOW_NAME,
    GROUP_NAME,
    PREFIX,
    SYSNAME,
    UNIQUE_HASH,
    FakeS3Client,
    FakeS3Mover,
    build_backup_tree,
)

pytestmark = pytest.mark.skipif(
    not rr.HAS_S3_SUPPORT,
    reason="amberstudio's S3 stack is unavailable (boto3 not installed)",
)

BACKUP_URL = f"s3://{BUCKET}/{PREFIX}"
ANALYSIS_URL = f"s3://{BUCKET}/analysis"

# `AnalysisSpec.rmsd()` needs no ProLIF and spans both legs' gating.
SPEC = AnalysisSpec.rmsd()


class _RecordingMover(FakeS3Mover):
    """A backup mover that also records uploads."""

    def __init__(self, root: Path, **kwargs: Any) -> None:
        # `**kwargs` forwards FakeS3Mover's `drop=`/`truncate=` so a recording mover can
        # also simulate a download failure -- needed to exercise keep-going on CBFE.
        super().__init__(root, **kwargs)
        self.uploads: list[tuple[Any, str]] = []

    def upload(self, local_path: Any, remote_path: str, logger: Any = None, **kwargs: Any) -> None:
        del logger, kwargs
        self.uploads.append((local_path, remote_path))


class _FakePipeline:
    """Stands in for ``Pipeline``: records the captured script and the appended flow."""

    instances: list["_FakePipeline"] = []

    def __init__(self, name: str, **kwargs: Any) -> None:
        self.name = name
        self.kwargs = kwargs
        self.creation_script_path: Optional[Path] = Path("/somewhere/inside/amberscope.py")
        self.creation_script_name: Optional[str] = "amberscope.py"
        self.creation_script_text: Optional[str] = "# whatever infer_invocation_script picked"
        self.appended: list[Any] = []
        self.launched = False
        self.script_at_append: Optional[tuple[Optional[Path], Optional[str], Optional[str]]] = None
        self.logger = logging.getLogger(f"fake_pipeline_{name}")
        self.flow = type("_FakeFlow", (), {"nodes": []})()
        _FakePipeline.instances.append(self)

    def append_flow(self, flow: Any) -> None:
        self.script_at_append = (
            self.creation_script_path,
            self.creation_script_name,
            self.creation_script_text,
        )
        self.appended.append(flow)

    def launch(self) -> None:
        self.launched = True
        # Runs nothing, but ends the way a clean launch does: every node COMPLETED.
        for node in self.get_node_map().values():
            node.status = WorkNodeStatus.COMPLETED

    def get_node_map(self) -> dict[str, Any]:
        return {node.id: node for flow in self.appended for node in flow.dag.nodes}


@pytest.fixture
def fake_pipeline(monkeypatch: pytest.MonkeyPatch) -> type[_FakePipeline]:
    """Replace ``Pipeline`` so ``analyze()`` never runs real analysis nodes."""
    _FakePipeline.instances.clear()
    monkeypatch.setattr(rr, "Pipeline", _FakePipeline)
    return _FakePipeline


def _runner(backup_root: Path, tmp_path: Path, **kwargs: Any) -> rr.S3BackupAnalysisRunner:
    mover = kwargs.pop("s3_mover", None) or _RecordingMover(backup_root)
    return rr.S3BackupAnalysisRunner(
        s3_backup_url=BACKUP_URL,
        output_root=tmp_path / "stage",
        spec=kwargs.pop("spec", SPEC),
        s3_client=FakeS3Client(backup_root),
        s3_mover=mover,
        **kwargs,
    )


# ---------------------------------------------------------------------------
# close_pipeline_loggers
# ---------------------------------------------------------------------------


def test_close_pipeline_loggers_closes_pipeline_and_node_handlers(tmp_path: Path) -> None:
    """The extracted implementation, asserted where it now lives.

    ``S3TarZekeAnalysisRunner._close_pipeline_loggers`` delegates here, and its own
    test asserts the delegation still works.
    """
    pipeline_log = logging.getLogger("test_rerun_runner_pipeline_logger")
    node_log = logging.getLogger("test_rerun_runner_node_logger")
    pipeline_log.handlers.clear()
    node_log.handlers.clear()
    pipeline_handler = logging.FileHandler(tmp_path / "pipeline.log", mode="w")
    node_handler = logging.FileHandler(tmp_path / "node.log", mode="w")
    pipeline_log.addHandler(pipeline_handler)
    node_log.addHandler(node_handler)

    fake_node = type("FakeNode", (), {"node_logger": node_log})()
    fake_pipeline = type(
        "FakePipelineWithLoggers",
        (),
        {"logger": pipeline_log, "flow": type("FakeFlow", (), {"nodes": [fake_node]})()},
    )()

    rr.close_pipeline_loggers(fake_pipeline)

    assert pipeline_log.handlers == []
    assert node_log.handlers == []
    assert pipeline_handler.stream is None
    assert node_handler.stream is None


def test_close_pipeline_loggers_visits_a_shared_logger_once(tmp_path: Path) -> None:
    """``Pipeline.logger`` *is* the global ``amberstudio`` logger.

    Stripping it is the only reason a second pipeline's ``set_logger`` attaches to its
    own log file instead of appending to the first's -- so the shared-logger path has
    to work, not merely not crash.
    """
    shared = logging.getLogger("test_rerun_runner_shared_logger")
    shared.handlers.clear()
    shared.addHandler(logging.FileHandler(tmp_path / "shared.log", mode="w"))

    nodes = [type("FakeNode", (), {"node_logger": shared})() for _ in range(3)]
    fake_pipeline = type(
        "FakePipelineWithLoggers",
        (),
        {"logger": shared, "flow": type("FakeFlow", (), {"nodes": nodes})()},
    )()

    rr.close_pipeline_loggers(fake_pipeline)
    assert shared.handlers == []


def test_close_logger_ignores_non_loggers() -> None:
    rr.close_logger(None, set())
    rr.close_logger("not a logger", set())


# ---------------------------------------------------------------------------
# Pure helpers
# ---------------------------------------------------------------------------


def test_the_rerun_subprefix_is_the_default_and_is_opt_out() -> None:
    assert rr.compose_analysis_url(ANALYSIS_URL) == f"{ANALYSIS_URL}/rerun"
    assert rr.compose_analysis_url(f"{ANALYSIS_URL}/") == f"{ANALYSIS_URL}/rerun"
    assert rr.compose_analysis_url(ANALYSIS_URL, None) == ANALYSIS_URL
    assert rr.compose_analysis_url(ANALYSIS_URL, "reanalysis") == f"{ANALYSIS_URL}/reanalysis"


def test_symbolic_states_always_validate() -> None:
    rr.validate_states(("first", "last"), ("0.00000", "1.00000"), where="t0_complex")


def test_an_endpoint_lambda_validates() -> None:
    rr.validate_states((0.0, 1.0), ("0.00000", "1.00000"), where="t0_complex")


def test_an_intermediate_lambda_is_rejected_naming_what_is_available() -> None:
    """A backup only carries the endpoints; without this it fails deep in
    ``ScopeStateSlice.resolve_state_key``, after everything has been staged."""
    with pytest.raises(ValueError, match=r"0\.00000, 1\.00000"):
        rr.validate_states((0.5,), ("0.00000", "1.00000"), where="t0_complex")


def test_empty_states_is_rejected() -> None:
    with pytest.raises(ValueError, match="`states` is empty"):
        rr.validate_states((), ("0.00000",), where="t0_complex")


def test_a_trial_with_no_window_is_rejected() -> None:
    with pytest.raises(ValueError, match="no trajectory window"):
        rr.validate_states(("first",), (), where="t0_complex")


# ---------------------------------------------------------------------------
# Stages
# ---------------------------------------------------------------------------


def test_index_is_cached_and_finds_the_group(backup_root: Path, tmp_path: Path) -> None:
    runner = _runner(backup_root, tmp_path)
    index = runner.index()
    assert runner.index() is index
    assert [group.name for group in runner.groups()] == [GROUP_NAME]


def test_plan_excludes_the_restart_node_and_the_trajectories_on_request(backup_root: Path, tmp_path: Path) -> None:
    runner = _runner(backup_root, tmp_path, need_trajectories=False)
    plan = runner.plan()[GROUP_NAME]
    assert not any(item.key.endswith(".nc") for item in plan)
    assert all(item.role != "restart" for item in plan)
    assert plan.dest_root.name == TRIALS_DIRNAME


def test_an_empty_selection_says_what_was_available(backup_root: Path, tmp_path: Path) -> None:
    runner = _runner(backup_root, tmp_path, trials=[99])
    with pytest.raises(FileNotFoundError, match="no node directory matching the selection"):
        runner.plan()


def test_fetch_stages_every_trial(backup_root: Path, tmp_path: Path) -> None:
    runner = _runner(backup_root, tmp_path)
    staged = runner.fetch()[GROUP_NAME]
    assert [t.node_id for t in staged.trials] == [
        f"t0_complex_{FLOW_NAME}",
        f"t1_complex_{FLOW_NAME}",
    ]
    assert staged.sysname == SYSNAME
    assert staged.group.unique_hash == UNIQUE_HASH
    assert staged.group.date_str == DATE
    assert runner.fetch() is not None


def test_fetch_validates_states_before_anything_is_launched(backup_root: Path, tmp_path: Path) -> None:
    runner = _runner(backup_root, tmp_path, states=(0.5,))
    with pytest.raises(ValueError, match="is not in the backup"):
        runner.fetch()


def test_a_trial_filter_narrows_the_staged_run(backup_root: Path, tmp_path: Path) -> None:
    runner = _runner(backup_root, tmp_path, trials=[1])
    staged = runner.fetch()[GROUP_NAME]
    assert [t.trial for t in staged.trials] == [1]


def test_a_legs_only_filter_takes_the_wanted_pairs_branch(tmp_path: Path) -> None:
    """``fetch()`` special-cases ``trials is None and legs is None`` to mean "every
    pair the group holds"; a ``legs``-only restriction (``trials`` left ``None``)
    must take the *other* branch, through
    :meth:`~amberscope.rerun.runner.S3BackupAnalysisRunner._wanted_pairs`. Every
    other test here either restricts by ``trials`` or restricts nothing at all, so
    that branch had no coverage.

    Exercised directly against ``_wanted_pairs`` (not a full ``fetch()``): the shared
    test harness's node payloads are all named ``complex_<sys>...`` regardless of the
    ``leg`` a node directory claims, so staging a ``binder`` leg through it would trip
    the (correct) artifact-class guard rail on an unrelated basis -- a harness
    limitation, not a real constraint on this branch.
    """
    keys = [
        f"{PREFIX}/{GROUP_NAME}/t0_complex-{GROUP_NAME}/a.tar.zst",
        f"{PREFIX}/{GROUP_NAME}/t0_binder-{GROUP_NAME}/a.tar.zst",
        f"{PREFIX}/{GROUP_NAME}/t1_complex-{GROUP_NAME}/a.tar.zst",
        f"{PREFIX}/{GROUP_NAME}/t1_binder-{GROUP_NAME}/a.tar.zst",
    ]
    from amberscope.rerun.index import BackupObject, build_index

    group = build_index([BackupObject(key, 1) for key in keys], bucket=BUCKET, prefix=PREFIX).only_group()

    runner = rr.S3BackupAnalysisRunner(
        s3_backup_url=BACKUP_URL,
        output_root=tmp_path / "stage",
        spec=SPEC,
        legs=["binder"],
        s3_client=FakeS3Client(tmp_path),
        s3_mover=_RecordingMover(tmp_path),
    )
    assert runner.trials is None
    assert runner._wanted_pairs(group) == [(0, "binder"), (1, "binder")]


def test_an_unknown_node_directory_aborts_the_index(backup_root: Path, tmp_path: Path, source_files: Path) -> None:
    mystery = backup_root / PREFIX / GROUP_NAME / f"mystery_node-{GROUP_NAME}"
    mystery.mkdir(parents=True)
    (mystery / "thing.txt").write_text("x", encoding="utf-8")
    runner = _runner(backup_root, tmp_path)
    with pytest.raises(UnknownBackupLayoutError, match="mystery_node"):
        runner.index()


# ---------------------------------------------------------------------------
# analyze()
# ---------------------------------------------------------------------------


def test_analyze_builds_one_pipeline_per_group_and_launches_it(
    backup_root: Path, tmp_path: Path, fake_pipeline: type[_FakePipeline]
) -> None:
    runner = _runner(backup_root, tmp_path)
    results = runner.analyze()

    assert len(results) == 1
    result = results[0]
    assert result.launched is True
    assert result.group_name == GROUP_NAME
    assert result.trials == [(0, "complex"), (1, "complex")]
    assert len(fake_pipeline.instances) == 1
    assert fake_pipeline.instances[0].kwargs["only_systems"] == {SYSNAME}


def test_the_published_node_ids_are_built_from_the_reconstructed_md_ids(
    backup_root: Path, tmp_path: Path, fake_pipeline: type[_FakePipeline]
) -> None:
    runner = _runner(backup_root, tmp_path)
    node_ids = runner.analyze()[0].node_ids
    assert node_ids
    assert "scope_trial_collect" in node_ids
    assert "scope_trial_report" in node_ids
    assert any(node_id.endswith(f"t0_complex_{FLOW_NAME}_first") for node_id in node_ids)


def test_a_dry_run_downloads_nothing_and_launches_nothing(backup_root: Path, tmp_path: Path) -> None:
    mover = _RecordingMover(backup_root)
    runner = _runner(backup_root, tmp_path, s3_mover=mover, dry_run=True)
    results = runner.run()

    assert [r.group_name for r in results] == [GROUP_NAME]
    assert all(not r.launched for r in results)
    assert mover.calls == []
    assert not (tmp_path / "stage" / GROUP_NAME).exists()


def test_a_dry_run_still_resolves_the_flow_name_and_destination(backup_root: Path, tmp_path: Path) -> None:
    runner = _runner(backup_root, tmp_path, dry_run=True, s3_analysis_url=ANALYSIS_URL)
    result = runner.run()[0]
    assert result.flow_name.name == FLOW_NAME
    assert result.flow_name.source == "script_object"
    assert result.analysis_url == f"{ANALYSIS_URL}/rerun"


# ---------------------------------------------------------------------------
# Overwrite safety
# ---------------------------------------------------------------------------


def test_the_default_destination_is_a_rerun_subprefix(
    backup_root: Path, tmp_path: Path, fake_pipeline: type[_FakePipeline]
) -> None:
    """Layer 1. The prefix is caller-chosen in a live run too, so a reader pointed at
    the sub-prefix sees exactly a live run's structure."""
    runner = _runner(backup_root, tmp_path, s3_analysis_url=ANALYSIS_URL)
    assert runner.analyze()[0].analysis_url == f"{ANALYSIS_URL}/rerun"


def test_the_subprefix_can_be_opted_out_of(
    backup_root: Path, tmp_path: Path, fake_pipeline: type[_FakePipeline]
) -> None:
    runner = _runner(backup_root, tmp_path, s3_analysis_url=ANALYSIS_URL, rerun_subprefix=None)
    assert runner.analyze()[0].analysis_url == ANALYSIS_URL


def _seed_destination(backup_root: Path, *, subprefix: str = "rerun") -> Path:
    """Put an object where the rerun would publish, so the pre-flight check fires."""
    existing = backup_root / "analysis" / subprefix / GROUP_NAME / f"scope_trial_collect-{GROUP_NAME}"
    existing.mkdir(parents=True)
    target = existing / "scope-trial-summary_jmc28.csv.tar.zst"
    target.write_bytes(b"previous run")
    return target


def test_an_existing_destination_aborts_before_anything_runs(
    backup_root: Path, tmp_path: Path, fake_pipeline: type[_FakePipeline]
) -> None:
    """Layer 2, at the **runner** level.

    ``_try_and_skip`` is hardcoded ``False`` and fires inside ``_run``, after the
    analysis has already been computed -- so it is not usable as this guard.
    """
    _seed_destination(backup_root)
    runner = _runner(backup_root, tmp_path, s3_analysis_url=ANALYSIS_URL)
    with pytest.raises(rr.RerunDestinationExistsError, match="already holds 1 object"):
        runner.analyze()
    assert fake_pipeline.instances == []


def test_the_abort_message_names_the_offending_keys_and_the_escape_hatch(
    backup_root: Path, tmp_path: Path, fake_pipeline: type[_FakePipeline]
) -> None:
    _seed_destination(backup_root)
    runner = _runner(backup_root, tmp_path, s3_analysis_url=ANALYSIS_URL)
    with pytest.raises(rr.RerunDestinationExistsError) as excinfo:
        runner.analyze()
    message = str(excinfo.value)
    assert "scope_trial_collect" in message
    assert "--allow-overwrite" in message
    assert "delete=False" in message


def test_allow_overwrite_proceeds(
    backup_root: Path, tmp_path: Path, fake_pipeline: type[_FakePipeline], caplog: pytest.LogCaptureFixture
) -> None:
    _seed_destination(backup_root)
    runner = _runner(backup_root, tmp_path, s3_analysis_url=ANALYSIS_URL, allow_overwrite=True)
    with caplog.at_level(logging.WARNING, logger="amberscope.rerun.runner"):
        results = runner.analyze()
    assert results[0].launched is True
    assert any("allow_overwrite=True" in record.message for record in caplog.records)


def test_the_default_subprefix_is_what_keeps_a_live_destination_clear(
    backup_root: Path, tmp_path: Path, fake_pipeline: type[_FakePipeline]
) -> None:
    """A live run's own objects sit at ``analysis/<group>/``; the rerun defaults to
    ``analysis/rerun/<group>/``, so layer 1 alone already avoids the collision."""
    live = backup_root / "analysis" / GROUP_NAME / f"scope_trial_collect-{GROUP_NAME}"
    live.mkdir(parents=True)
    (live / "scope-trial-summary_jmc28.csv.tar.zst").write_bytes(b"live run")

    runner = _runner(backup_root, tmp_path, s3_analysis_url=ANALYSIS_URL)
    assert runner.analyze()[0].launched is True

    collided = _runner(backup_root, tmp_path, s3_analysis_url=ANALYSIS_URL, rerun_subprefix=None)
    with pytest.raises(rr.RerunDestinationExistsError):
        collided.analyze()


def test_the_object_metadata_marks_the_upload_as_a_rerun(backup_root: Path, tmp_path: Path) -> None:
    """Layer 3: invisible to a key-grammar reader, free to ``HEAD``."""
    runner = _runner(backup_root, tmp_path)
    staged = runner.fetch()[GROUP_NAME]
    metadata = runner.object_metadata(staged)
    assert metadata["amberscope-rerun"] == "1"
    assert metadata["amberscope-rerun-source"] == BACKUP_URL
    assert metadata["amberscope-rerun-group"] == GROUP_NAME
    assert metadata["amberscope-rerun-flow-name"] == FLOW_NAME
    assert metadata["amberscope-rerun-flow-name-source"] == "script_object"


def test_the_uploader_is_the_pinned_leaf_carrying_the_metadata(backup_root: Path, tmp_path: Path) -> None:
    runner = _runner(backup_root, tmp_path)
    staged = runner.fetch()[GROUP_NAME]
    kwargs = runner._analysis_kwargs(staged)
    assert kwargs["node_cls"] is ScopeRerunS3AnalysisBackup
    assert kwargs["unique_hash"] == UNIQUE_HASH
    assert isinstance(kwargs["unique_hash"], str), "the 8-char hex string, not an int"
    assert kwargs["date_str"] == DATE
    assert kwargs["s3_config"].metadata["amberscope-rerun"] == "1"


# ---------------------------------------------------------------------------
# The captured script object
# ---------------------------------------------------------------------------


def test_the_captured_script_is_overridden_before_the_flow_is_appended(
    backup_root: Path, tmp_path: Path, fake_pipeline: type[_FakePipeline]
) -> None:
    """``_setup_new_node`` pushes the script onto every node at append time.

    Setting it afterwards would leave every node carrying whatever
    ``infer_invocation_script`` picked -- which, since it excludes only frames under
    *amberstudio's* root, is an amberscope source file.
    """
    runner = _runner(backup_root, tmp_path)
    runner.analyze()

    pipeline = fake_pipeline.instances[0]
    assert pipeline.script_at_append is not None
    path_at_append, name_at_append, text_at_append = pipeline.script_at_append
    assert path_at_append is None
    assert name_at_append == rr.SCRIPT_OBJECT_NAME
    assert text_at_append is not None and "scopererun" in text_at_append


def test_the_script_object_name_has_exactly_one_dot() -> None:
    """``_stage_script`` does ``stem, suffix = script_name.split(".")``.

    That is an unpack into exactly two, so a second dot raises ``ValueError``, is
    caught, and silently drops the ``.py`` tail -- leaving an object nothing
    recognizes as Python.
    """
    assert rr.SCRIPT_OBJECT_NAME.count(".") == 1
    stem, suffix = rr.SCRIPT_OBJECT_NAME.split(".")
    assert (stem, suffix) == ("scopererun", "py")


def test_the_captured_script_is_valid_python_and_records_the_provenance() -> None:
    from amberscope.rerun.index import FLOW_NAME_FROM_SCRIPT, FlowName

    text = rr.build_creation_script(
        source_url=BACKUP_URL,
        group_name=GROUP_NAME,
        sysname=SYSNAME,
        unique_hash=UNIQUE_HASH,
        date_str=DATE,
        flow_name=FlowName(FLOW_NAME, FLOW_NAME_FROM_SCRIPT),
        node_ids=["scope_trial_collect", "scope_ligand_rmsd_t0_complex_abfe_first"],
        argv=["s3://bucket/backup", "--out", "./rerun"],
    )

    compile(text, "scopererun.py", "exec")
    assert BACKUP_URL in text
    assert GROUP_NAME in text
    assert UNIQUE_HASH in text
    assert DATE in text
    assert FLOW_NAME_FROM_SCRIPT in text
    assert "RunConfigFile` is absent" in text or "RunConfigFile" in text
    assert "ARGV = ['s3://bucket/backup', '--out', './rerun']" in text
    assert "__main__" in text
    assert "scope_trial_collect" in text


def test_the_captured_script_survives_an_empty_argv() -> None:
    from amberscope.rerun.index import FLOW_NAME_PLACEHOLDER, FlowName

    text = rr.build_creation_script(
        source_url=BACKUP_URL,
        group_name=GROUP_NAME,
        sysname=SYSNAME,
        unique_hash=UNIQUE_HASH,
        date_str=DATE,
        flow_name=FlowName("unknownflow", FLOW_NAME_PLACEHOLDER),
        node_ids=[],
        argv=[],
    )
    compile(text, "scopererun.py", "exec")
    assert "<library call>" in text


# ---------------------------------------------------------------------------
# Several groups
# ---------------------------------------------------------------------------


def test_several_groups_each_get_their_own_pipeline(
    tmp_path: Path, source_files: Path, fake_pipeline: type[_FakePipeline]
) -> None:
    root = tmp_path / "bucket"
    build_backup_tree(root, source_files, group_name=f"{SYSNAME}-aaaaaaaa-2026-06-30", trials=(0,))
    build_backup_tree(root, source_files, group_name=f"{SYSNAME}-bbbbbbbb-2026-07-01", trials=(0,))

    runner = rr.S3BackupAnalysisRunner(
        s3_backup_url=BACKUP_URL,
        output_root=tmp_path / "stage",
        spec=SPEC,
        s3_client=FakeS3Client(root),
        s3_mover=_RecordingMover(root),
    )
    results = runner.analyze()
    assert [r.group_name for r in results] == [
        f"{SYSNAME}-aaaaaaaa-2026-06-30",
        f"{SYSNAME}-bbbbbbbb-2026-07-01",
    ]
    assert [r.unique_hash for r in results] == ["aaaaaaaa", "bbbbbbbb"]
    assert len(fake_pipeline.instances) == 2


def test_one_group_can_be_selected(tmp_path: Path, source_files: Path) -> None:
    root = tmp_path / "bucket"
    build_backup_tree(root, source_files, group_name=f"{SYSNAME}-aaaaaaaa-2026-06-30", trials=(0,))
    build_backup_tree(root, source_files, group_name=f"{SYSNAME}-bbbbbbbb-2026-07-01", trials=(0,))

    runner = rr.S3BackupAnalysisRunner(
        s3_backup_url=BACKUP_URL,
        output_root=tmp_path / "stage",
        spec=SPEC,
        group=f"{SYSNAME}-bbbbbbbb-2026-07-01",
        s3_client=FakeS3Client(root),
        s3_mover=_RecordingMover(root),
        dry_run=True,
    )
    assert [r.group_name for r in runner.run()] == [f"{SYSNAME}-bbbbbbbb-2026-07-01"]


class _MoverWithOwnClient:
    """An analysis mover carrying its *own* client, as an injected ``S3Mover`` would.

    A real ``S3Mover`` built for the analysis destination may hold a different
    ``S3Config`` -- region or ``endpoint_url`` -- than the one built for the backup.
    """

    def __init__(self, root: Path) -> None:
        self.s3_client = FakeS3Client(root)
        self.uploads: list[tuple[Any, str]] = []

    def upload(self, local_path: Any, remote_path: str, logger: Any = None, **kwargs: Any) -> None:
        del logger, kwargs
        self.uploads.append((local_path, remote_path))

    def list_keys(self, remote_prefix: Any, logger: Any = None) -> list[str]:
        """``S3Mover.list_keys``: what the recorded uploads put under the prefix."""
        del logger
        return filter_keys(keys_from_uploads(self.uploads), remote_prefix)


def test_the_preflight_check_reads_the_endpoint_the_upload_will_write_to(
    backup_root: Path, tmp_path: Path, fake_pipeline: type[_FakePipeline]
) -> None:
    """The guard must interrogate the *analysis* client, not the backup one.

    Bound to the backup client, the check would list a prefix on one endpoint while
    ``ScopeRerunS3AnalysisBackup`` PUTs to another: it would find nothing, pass, and
    overwrite a live run's output anyway. Here the pre-existing object exists *only* on
    the analysis endpoint, so the abort proves which client was consulted.
    """
    analysis_root = tmp_path / "analysis-endpoint"
    analysis_root.mkdir()
    _seed_destination(analysis_root)

    runner = _runner(
        backup_root,
        tmp_path,
        s3_analysis_url=ANALYSIS_URL,
        s3_analysis_mover=_MoverWithOwnClient(analysis_root),
    )

    with pytest.raises(rr.RerunDestinationExistsError, match="already holds 1 object"):
        runner.analyze()
    assert fake_pipeline.instances == [], "nothing should have run"


def test_without_an_analysis_mover_the_check_falls_back_to_the_backup_client(
    backup_root: Path, tmp_path: Path, fake_pipeline: type[_FakePipeline]
) -> None:
    """One client addressing both buckets is the ordinary single-account case."""
    _seed_destination(backup_root)
    runner = _runner(backup_root, tmp_path, s3_analysis_url=ANALYSIS_URL)
    with pytest.raises(rr.RerunDestinationExistsError, match="already holds 1 object"):
        runner.analyze()
    assert fake_pipeline.instances == []


def test_a_relative_output_root_is_resolved_to_an_absolute_path(backup_root: Path, tmp_path: Path) -> None:
    """`output_root` becomes `Pipeline.cwd`, every `work_dir`, and every `trial_dir`.

    `setup_workdir` is a bare ``Path(cwd) / node_out_dir``, so a relative root leaves all of
    them relative; a node resolving one against anything but the launching process's cwd then
    re-creates the entire ``<root>/<group>/<sysname>/`` tree inside its own work_dir. Observed
    in the field as a full duplicate run tree nested under
    ``scope_rem_flux_.../rerun/<group>/<sysname>/``.
    """
    runner = rr.S3BackupAnalysisRunner(
        s3_backup_url=BACKUP_URL,
        output_root=Path("relative-out"),
        spec=SPEC,
        s3_client=FakeS3Client(backup_root),
        s3_mover=_RecordingMover(backup_root),
    )
    assert runner.output_root.is_absolute()
    assert runner.output_root.name == "relative-out"


def test_every_staged_path_handed_to_the_pipeline_is_absolute(
    backup_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The guarantee that matters downstream, asserted on real staged output."""
    monkeypatch.chdir(tmp_path)
    runner = _runner_with_output(backup_root, Path("relative-out"))
    staged = runner.fetch()
    for run in staged.values():
        assert run.cwd.is_absolute(), run.cwd
        for trial in run.trials:
            assert trial.directory.is_absolute(), trial.directory


def _runner_with_output(backup_root: Path, output_root: Path) -> rr.S3BackupAnalysisRunner:
    return rr.S3BackupAnalysisRunner(
        s3_backup_url=BACKUP_URL,
        output_root=output_root,
        spec=SPEC,
        s3_client=FakeS3Client(backup_root),
        s3_mover=_RecordingMover(backup_root),
    )


# ---------------------------------------------------------------------------
# Per-ligand scoping (ATTMOS/amberscope#28)
# ---------------------------------------------------------------------------

EDGE_SYSNAME = "ejm31~jmc27"
EDGE_UNIQUE_HASH = "e1e2e3e4"
EDGE_GROUP_NAME = f"{EDGE_SYSNAME}-{EDGE_UNIQUE_HASH}-{DATE}"


def _edge_backup_root(tmp_path: Path) -> Path:
    """A synthetic backup tree named as an edge (``sysname`` carries ``~``).

    Not built off the shared ``backup_root``/``source_files`` fixtures: those are
    written for the vertex ``SYSNAME`` ("jmc28"), and ``build_backup_tree`` reads
    each node's source files by a ``{sysname}``-embedded filename, so an edge run
    needs its own source directory too.
    """
    from tests.rerun._backup_harness import write_source_files

    source = write_source_files(tmp_path / "_originals_edge", sysname=EDGE_SYSNAME)
    root = tmp_path / "bucket_edge"
    build_backup_tree(root, source, group_name=EDGE_GROUP_NAME, sysname=EDGE_SYSNAME, trials=(0,))
    return root


def test_ligands_and_allow_pooled_ligands_are_forwarded_to_the_flow(
    backup_root: Path, tmp_path: Path, fake_pipeline: type[_FakePipeline]
) -> None:
    """``S3BackupAnalysisRunner`` stores both and hands them verbatim to
    ``ScopeRerunFlow`` in ``_analyze_one``; asserted here through the node ids the
    injector actually built, which is the only externally observable proof that
    forwarding happened rather than being silently dropped."""
    ligand = LigandTarget(label="lig1", selection="resname LIG")
    runner = _runner(backup_root, tmp_path, spec=AnalysisSpec.ligand_rmsd(), ligands=(ligand,))
    assert runner.ligands == (ligand,)
    assert runner.allow_pooled_ligands is False

    node_ids = runner.analyze()[0].node_ids
    assert any(node_id.endswith("_lig1") for node_id in node_ids), node_ids


def test_allow_pooled_ligands_is_forwarded_and_suppresses_guard_b(backup_root: Path, tmp_path: Path) -> None:
    """The vertex backup never trips guard B (L2's "a vertex is never refused"), so
    this only proves the flag reaches the runner attribute and that ``plan()``
    still succeeds when it is set alongside an empty ligand list."""
    runner = _runner(backup_root, tmp_path, spec=AnalysisSpec.ligand_rmsd(), allow_pooled_ligands=True)
    assert runner.allow_pooled_ligands is True
    assert runner.plan()  # does not raise


def test_an_edge_backup_with_per_ligand_factories_and_no_ligands_is_refused(tmp_path: Path) -> None:
    """Guard B, exercised through the runner's own ``plan()`` rather than through
    ``check_edge_ligands`` directly -- this is what proves the guard is actually
    wired into the runner and not just unit-tested in isolation."""
    root = _edge_backup_root(tmp_path)
    runner = rr.S3BackupAnalysisRunner(
        s3_backup_url=BACKUP_URL,
        output_root=tmp_path / "stage",
        spec=AnalysisSpec.ligand_rmsd(),
        s3_client=FakeS3Client(root),
        s3_mover=_RecordingMover(root),
        group=EDGE_GROUP_NAME,
    )
    with pytest.raises(ValueError, match="dual-topology edge"):
        runner.plan()


def test_the_guard_fires_on_dry_run_and_the_mover_records_zero_downloads(tmp_path: Path) -> None:
    """The load-bearing constraint (L3): ``plan()`` runs both guards *before*
    ``build_download_plan``, and a dry run returns straight after ``plan()`` --
    so the refusal must happen, and the mover must never be asked to download
    anything, on the one invocation shape a user runs to check before paying for
    the transfer."""
    root = _edge_backup_root(tmp_path)
    mover = _RecordingMover(root)
    runner = rr.S3BackupAnalysisRunner(
        s3_backup_url=BACKUP_URL,
        output_root=tmp_path / "stage",
        spec=AnalysisSpec.ligand_rmsd(),
        s3_client=FakeS3Client(root),
        s3_mover=mover,
        group=EDGE_GROUP_NAME,
        dry_run=True,
    )
    with pytest.raises(ValueError, match="dual-topology edge"):
        runner.run()
    assert mover.calls == []
    assert not (tmp_path / "stage" / EDGE_GROUP_NAME).exists()


def test_a_vertex_sysname_is_never_refused(backup_root: Path, tmp_path: Path) -> None:
    """The vertex counterpart of the previous two tests: ``SYSNAME`` ("jmc28")
    carries no ``~``, so guard B must stay silent even for a spec built entirely
    out of per-ligand factories and an empty ligand list."""
    runner = _runner(backup_root, tmp_path, spec=AnalysisSpec.ligand_rmsd())
    assert runner.plan()  # does not raise


def test_dual_topology_ligands_on_the_edge_backup_satisfies_the_guard(tmp_path: Path) -> None:
    """The escape route named in guard B's own message: passing
    ``dual_topology_ligands()`` (what ``--dual-topology`` expands to) makes the same
    edge backup that guard B refused above plan successfully."""
    root = _edge_backup_root(tmp_path)
    runner = rr.S3BackupAnalysisRunner(
        s3_backup_url=BACKUP_URL,
        output_root=tmp_path / "stage",
        spec=AnalysisSpec.ligand_rmsd(),
        s3_client=FakeS3Client(root),
        s3_mover=_RecordingMover(root),
        group=EDGE_GROUP_NAME,
        ligands=dual_topology_ligands(),
    )
    assert runner.plan()  # does not raise


# ---------------------------------------------------------------------------
# Campaign sweep: ligand-coherent leg partitioning
# (amberscope_plans/scopererun-campaign-sweep-26-08-14.md)
# ---------------------------------------------------------------------------

CBFE_LEGS = ["complex", "binder_src", "binder_dst"]
DUAL_LIGANDS = dual_topology_ligands()
# A per-ligand factory, so the split is load-bearing: with a pooling-only spec
# nothing downstream would distinguish a partitioned run from an unpartitioned one.
CBFE_SPEC = AnalysisSpec.ligand_rmsd()


def _cbfe_runner(cbfe_backup_root: Path, tmp_path: Path, **kwargs: Any) -> rr.S3BackupAnalysisRunner:
    mover = kwargs.pop("s3_mover", None) or _RecordingMover(cbfe_backup_root)
    kwargs.setdefault("legs", CBFE_LEGS)
    kwargs.setdefault("ligands", DUAL_LIGANDS)
    return rr.S3BackupAnalysisRunner(
        s3_backup_url=BACKUP_URL,
        output_root=tmp_path / "stage",
        spec=kwargs.pop("spec", CBFE_SPEC),
        s3_client=FakeS3Client(cbfe_backup_root),
        s3_mover=mover,
        **kwargs,
    )


def test_a_mixed_selection_splits_into_three_ligand_coherent_units(cbfe_backup_root: Path, tmp_path: Path) -> None:
    runner = _cbfe_runner(cbfe_backup_root, tmp_path)
    units = runner.units()
    assert [u.key for u in units] == [
        GROUP_NAME,
        f"{GROUP_NAME}_binder_src",
        f"{GROUP_NAME}_binder_dst",
    ]
    assert [u.split for u in units] == [True, True, True]
    assert [u.partition.legs for u in units] == [("complex",), ("binder_src",), ("binder_dst",)]
    assert [u.subdir for u in units] == ["complex", "binder_src", "binder_dst"]


def test_auto_legs_is_on_by_default(cbfe_backup_root: Path, tmp_path: Path) -> None:
    assert _cbfe_runner(cbfe_backup_root, tmp_path).auto_legs is True


def test_a_selection_restricted_to_one_single_ligand_leg_still_carries_its_suffix(
    cbfe_backup_root: Path, tmp_path: Path
) -> None:
    """``--leg binder_src --dual-topology`` was refused outright before ``auto_legs``.
    It now yields exactly ONE partition that nonetheless carries a non-empty suffix, so
    ``split`` is False (no staging subdirectory is needed -- there are no siblings to
    disambiguate) while the publish destination still moves to ``rerun_binder_src``.

    Pinning it because the two halves disagree by design: reading ``split`` alone would
    say "unpartitioned", and a future simplification that gated the suffix on ``split``
    would silently republish this run over a live ``rerun/`` prefix.
    """
    runner = _cbfe_runner(
        cbfe_backup_root,
        tmp_path,
        legs=["binder_src"],
        s3_analysis_url="s3://bucket/analysis",
    )
    (unit,) = runner.units()
    assert unit.split is False
    assert unit.subdir is None
    assert unit.partition.suffix == "_binder_src"
    assert [ligand.label for ligand in unit.partition.ligands] == ["lig1"]
    assert runner._resolve_analysis_url(unit.partition.suffix) == "s3://bucket/analysis/rerun_binder_src"


def test_one_edge_split_into_three_legs_stays_fail_fast(cbfe_backup_root: Path, tmp_path: Path) -> None:
    """``keep_going=None`` counts RUN GROUPS, not units.

    Auto-partitioning turns one edge into three units, so counting units would flip a
    deliberately narrowed single-edge run into keep-going and swallow a failed leg onto
    ``failures`` -- where a library caller that never inspects it sees a normal return
    with a third of the analysis quietly missing.
    """
    runner = _cbfe_runner(
        cbfe_backup_root,
        tmp_path,
        s3_mover=_RecordingMover(cbfe_backup_root, drop=(GROUP_NAME,)),
    )
    assert len(runner.units()) == 3, "precondition: this really is a multi-unit, single-group run"
    assert runner.keep_going is None
    with pytest.raises(IncompleteDownloadError):
        runner.analyze()
    assert runner.failures == []


def test_an_unsplit_run_group_produces_one_unit_whose_key_is_the_group_name(backup_root: Path, tmp_path: Path) -> None:
    """The non-CBFE case: no leg in :data:`~amberscope.rerun.ligands.SINGLE_LIGAND_LEGS`
    is selected, so ``units()`` degenerates to exactly one unit, and its key and
    ``subdir`` reproduce a pre-partitioning run's identity exactly."""
    runner = _runner(backup_root, tmp_path)
    (unit,) = runner.units()
    assert unit.key == GROUP_NAME
    assert unit.split is False
    assert unit.subdir is None


def test_each_unit_stages_into_its_own_cwd(cbfe_backup_root: Path, tmp_path: Path) -> None:
    runner = _cbfe_runner(cbfe_backup_root, tmp_path)
    staged = runner.fetch()
    cwds = {key: run.cwd for key, run in staged.items()}
    assert len(set(cwds.values())) == 3, "every unit must occupy a distinct Pipeline.cwd"
    assert cwds[GROUP_NAME].name == "complex"
    assert cwds[f"{GROUP_NAME}_binder_src"].name == "binder_src"
    assert cwds[f"{GROUP_NAME}_binder_dst"].name == "binder_dst"
    # All three partitions still live under the same run-group directory.
    assert len({cwd.parent for cwd in cwds.values()}) == 1


def test_partitions_plan_disjoint_objects(cbfe_backup_root: Path, tmp_path: Path) -> None:
    """No backup object is ever planned into two partitions, even though every
    partition is derived from the same run group's node listing."""
    runner = _cbfe_runner(cbfe_backup_root, tmp_path)
    plans = runner.plan()
    assert len(plans) == 3

    claimed: dict[str, str] = {}
    for unit_key, plan in plans.items():
        assert plan, f"{unit_key} planned no objects at all"
        for item in plan:
            assert item.key not in claimed, f"{item.key} planned by both {claimed[item.key]!r} and {unit_key!r}"
            claimed[item.key] = unit_key


def test_the_subprefix_gains_each_partitions_suffix(
    cbfe_backup_root: Path, tmp_path: Path, fake_pipeline: type[_FakePipeline]
) -> None:
    runner = _cbfe_runner(cbfe_backup_root, tmp_path, s3_analysis_url=ANALYSIS_URL)
    results = {r.unit_key: r for r in runner.analyze()}
    assert results[GROUP_NAME].analysis_url == f"{ANALYSIS_URL}/rerun"
    assert results[f"{GROUP_NAME}_binder_src"].analysis_url == f"{ANALYSIS_URL}/rerun_binder_src"
    assert results[f"{GROUP_NAME}_binder_dst"].analysis_url == f"{ANALYSIS_URL}/rerun_binder_dst"


def test_positional_ligand_assignment_reaches_the_published_node_ids(
    cbfe_backup_root: Path, tmp_path: Path, fake_pipeline: type[_FakePipeline]
) -> None:
    """``binder_src`` gets ``dual_topology_ligands()[0]`` (``lig1``), ``binder_dst``
    gets ``[1]`` (``lig2``) -- proven through the actually-injected node ids, not
    just the ``LegPartition`` object the partitioner returned."""
    runner = _cbfe_runner(cbfe_backup_root, tmp_path)
    results = {r.unit_key: r for r in runner.analyze()}
    src_ids = results[f"{GROUP_NAME}_binder_src"].node_ids
    dst_ids = results[f"{GROUP_NAME}_binder_dst"].node_ids
    assert any(nid.endswith("_lig1") for nid in src_ids)
    assert not any(nid.endswith("_lig2") for nid in src_ids)
    assert any(nid.endswith("_lig2") for nid in dst_ids)
    assert not any(nid.endswith("_lig1") for nid in dst_ids)


def test_no_rerun_subprefix_with_a_split_group_and_a_destination_is_refused(
    cbfe_backup_root: Path, tmp_path: Path
) -> None:
    runner = _cbfe_runner(cbfe_backup_root, tmp_path, s3_analysis_url=ANALYSIS_URL, rerun_subprefix=None)
    with pytest.raises(ValueError) as excinfo:
        runner.plan()
    message = str(excinfo.value)
    assert "rerun sub-prefix was disabled" in message
    assert "--no-rerun-subprefix" in message
    assert "--leg" in message


def test_no_rerun_subprefix_with_a_split_group_and_no_destination_is_fine(
    cbfe_backup_root: Path, tmp_path: Path
) -> None:
    """Silent in the absence of a destination: with no ``s3_analysis_url`` the
    sub-prefix is never composed at all, so there is nothing to collide."""
    runner = _cbfe_runner(cbfe_backup_root, tmp_path, rerun_subprefix=None)
    assert runner.plan()  # does not raise


def test_auto_legs_false_restores_guard_as_original_message_verbatim(cbfe_backup_root: Path, tmp_path: Path) -> None:
    with pytest.raises(ValueError) as expected:
        check_leg_ligand_scope({"complex", "binder_src", "binder_dst"}, DUAL_LIGANDS)

    runner = _cbfe_runner(cbfe_backup_root, tmp_path, auto_legs=False)
    with pytest.raises(ValueError) as actual:
        runner.plan()
    assert str(actual.value) == str(expected.value)


def test_auto_legs_false_never_reaches_the_partitioner(cbfe_backup_root: Path, tmp_path: Path) -> None:
    """``--no-auto-legs`` is a hard wall, not a partitioner that happens to return
    one partition: ``plan()``/``units()`` must never succeed once guard A refuses."""
    runner = _cbfe_runner(cbfe_backup_root, tmp_path, auto_legs=False)
    with pytest.raises(ValueError):
        runner.units()
    assert runner._units is None


# ---------------------------------------------------------------------------
# --max-total-bytes
# ---------------------------------------------------------------------------


def test_max_total_bytes_defaults_to_50_gib() -> None:
    assert rr.DEFAULT_MAX_TOTAL_BYTES == 50 * 1024**3


def test_the_byte_cap_aborts_naming_the_number_and_the_flag(cbfe_backup_root: Path, tmp_path: Path) -> None:
    runner = _cbfe_runner(cbfe_backup_root, tmp_path, max_total_bytes=1)
    with pytest.raises(rr.RerunTooLargeError) as excinfo:
        runner.plan()
    message = str(excinfo.value)
    assert "--max-total-bytes 1" in message
    assert rr.human_bytes(1) in message


def test_the_byte_cap_fires_on_a_dry_run_before_anything_downloads(cbfe_backup_root: Path, tmp_path: Path) -> None:
    mover = FakeS3Mover(cbfe_backup_root)
    runner = _cbfe_runner(cbfe_backup_root, tmp_path, max_total_bytes=1, s3_mover=mover, dry_run=True)
    with pytest.raises(rr.RerunTooLargeError):
        runner.run()
    assert mover.calls == []


def test_max_total_bytes_none_removes_the_cap(cbfe_backup_root: Path, tmp_path: Path) -> None:
    runner = _cbfe_runner(cbfe_backup_root, tmp_path, max_total_bytes=None)
    assert runner.plan()  # does not raise regardless of size


def test_a_generous_cap_is_not_tripped(cbfe_backup_root: Path, tmp_path: Path) -> None:
    runner = _cbfe_runner(cbfe_backup_root, tmp_path, max_total_bytes=rr.DEFAULT_MAX_TOTAL_BYTES)
    assert runner.plan()


# ---------------------------------------------------------------------------
# --keep-going / --fail-fast
# ---------------------------------------------------------------------------

_GOOD_GROUP = f"{SYSNAME}-aaaaaaaa-2026-06-30"
_BAD_GROUP = f"{SYSNAME}-bbbbbbbb-2026-06-30"


def _two_groups_one_broken(tmp_path: Path, source_files: Path) -> tuple[Path, FakeS3Mover]:
    """Two plain (non-CBFE) run groups; ``_BAD_GROUP``'s objects are never
    delivered, so its download always ends in
    :class:`~amberscope.rerun.fetch.IncompleteDownloadError`."""
    root = tmp_path / "bucket"
    build_backup_tree(root, source_files, group_name=_GOOD_GROUP, trials=(0,))
    build_backup_tree(root, source_files, group_name=_BAD_GROUP, trials=(0,))
    return root, FakeS3Mover(root, drop=(_BAD_GROUP,))


def test_keep_going_collects_the_failure_and_still_returns_the_good_unit(
    tmp_path: Path, source_files: Path, fake_pipeline: type[_FakePipeline]
) -> None:
    root, mover = _two_groups_one_broken(tmp_path, source_files)
    runner = rr.S3BackupAnalysisRunner(
        s3_backup_url=BACKUP_URL,
        output_root=tmp_path / "stage",
        spec=SPEC,
        s3_client=FakeS3Client(root),
        s3_mover=mover,
    )
    results = runner.analyze()
    assert [r.group_name for r in results] == [_GOOD_GROUP]
    assert len(fake_pipeline.instances) == 1
    assert [f.group_name for f in runner.failures] == [_BAD_GROUP]
    assert [f.unit for f in runner.failures] == [_BAD_GROUP]
    assert "IncompleteDownloadError" in runner.failures[0].error


def test_multi_group_keep_going_is_the_default(
    tmp_path: Path, source_files: Path, fake_pipeline: type[_FakePipeline], caplog: pytest.LogCaptureFixture
) -> None:
    """``keep_going=None`` (never set explicitly) resolves to ``True`` once there is
    more than one unit -- proven by the fact that this run does *not* raise even
    though nothing here passes ``keep_going`` at all."""
    root, mover = _two_groups_one_broken(tmp_path, source_files)
    runner = rr.S3BackupAnalysisRunner(
        s3_backup_url=BACKUP_URL,
        output_root=tmp_path / "stage",
        spec=SPEC,
        s3_client=FakeS3Client(root),
        s3_mover=mover,
    )
    assert runner.keep_going is None
    with caplog.at_level(logging.ERROR, logger="amberscope.rerun.runner"):
        runner.analyze()
    assert any("1 of 2 group/partition unit(s) failed" in record.message for record in caplog.records)


def test_fail_fast_re_raises_instead_of_collecting(
    tmp_path: Path, source_files: Path, fake_pipeline: type[_FakePipeline]
) -> None:
    root, mover = _two_groups_one_broken(tmp_path, source_files)
    runner = rr.S3BackupAnalysisRunner(
        s3_backup_url=BACKUP_URL,
        output_root=tmp_path / "stage",
        spec=SPEC,
        s3_client=FakeS3Client(root),
        s3_mover=mover,
        keep_going=False,
    )
    with pytest.raises(IncompleteDownloadError):
        runner.analyze()
    assert runner.failures == []


def test_a_single_failing_unit_defaults_to_fail_fast(tmp_path: Path, source_files: Path) -> None:
    """The other half of the ``keep_going=None`` default: exactly one unit resolves
    to fail-fast, which is what a user debugging one edge wants."""
    root = tmp_path / "bucket"
    build_backup_tree(root, source_files, group_name=GROUP_NAME, trials=(0,))
    runner = rr.S3BackupAnalysisRunner(
        s3_backup_url=BACKUP_URL,
        output_root=tmp_path / "stage",
        spec=SPEC,
        s3_client=FakeS3Client(root),
        s3_mover=FakeS3Mover(root, drop=(GROUP_NAME,)),
    )
    with pytest.raises(IncompleteDownloadError):
        runner.analyze()
    assert runner.failures == []


def test_keep_going_true_overrides_the_single_unit_default(tmp_path: Path, source_files: Path) -> None:
    root = tmp_path / "bucket"
    build_backup_tree(root, source_files, group_name=GROUP_NAME, trials=(0,))
    runner = rr.S3BackupAnalysisRunner(
        s3_backup_url=BACKUP_URL,
        output_root=tmp_path / "stage",
        spec=SPEC,
        s3_client=FakeS3Client(root),
        s3_mover=FakeS3Mover(root, drop=(GROUP_NAME,)),
        keep_going=True,
    )
    results = runner.analyze()
    assert results == []
    assert [f.group_name for f in runner.failures] == [GROUP_NAME]


# ---------------------------------------------------------------------------
# --group / --exclude-group
# ---------------------------------------------------------------------------


def _three_groups(tmp_path: Path, source_files: Path) -> tuple[Path, str, str, str]:
    root = tmp_path / "bucket"
    a, b, c = (f"{SYSNAME}-aaaaaaaa-2026-06-30", f"{SYSNAME}-bbbbbbbb-2026-06-30", f"{SYSNAME}-cccccccc-2026-06-30")
    build_backup_tree(root, source_files, group_name=a, trials=(0,))
    build_backup_tree(root, source_files, group_name=b, trials=(0,))
    build_backup_tree(root, source_files, group_name=c, trials=(0,))
    return root, a, b, c


def test_group_accepts_a_bare_string_for_one_group(tmp_path: Path, source_files: Path) -> None:
    root, a, _b, _c = _three_groups(tmp_path, source_files)
    runner = rr.S3BackupAnalysisRunner(
        s3_backup_url=BACKUP_URL,
        output_root=tmp_path / "stage",
        spec=SPEC,
        group=a,
        s3_client=FakeS3Client(root),
        s3_mover=_RecordingMover(root),
    )
    assert [g.name for g in runner.groups()] == [a]


def test_a_bare_group_string_is_not_iterated_character_by_character(tmp_path: Path) -> None:
    """The trap ``tuple(group)`` would fall into: ``str`` is a ``Sequence[str]``, so
    a naive normalization would turn one group name into one selector per
    character."""
    runner = rr.S3BackupAnalysisRunner(
        s3_backup_url=BACKUP_URL,
        output_root=tmp_path / "stage",
        spec=SPEC,
        group=GROUP_NAME,
        s3_client=object(),
        s3_mover=object(),
    )
    assert runner.group == (GROUP_NAME,)


def test_group_accepts_a_list_and_keeps_the_callers_order(tmp_path: Path, source_files: Path) -> None:
    root, a, b, _c = _three_groups(tmp_path, source_files)
    runner = rr.S3BackupAnalysisRunner(
        s3_backup_url=BACKUP_URL,
        output_root=tmp_path / "stage",
        spec=SPEC,
        group=[b, a],
        s3_client=FakeS3Client(root),
        s3_mover=_RecordingMover(root),
    )
    assert [g.name for g in runner.groups()] == [b, a]


def test_a_repeated_group_name_is_planned_once(tmp_path: Path, source_files: Path) -> None:
    root, a, _b, _c = _three_groups(tmp_path, source_files)
    runner = rr.S3BackupAnalysisRunner(
        s3_backup_url=BACKUP_URL,
        output_root=tmp_path / "stage",
        spec=SPEC,
        group=[a, a],
        s3_client=FakeS3Client(root),
        s3_mover=_RecordingMover(root),
    )
    assert [g.name for g in runner.groups()] == [a]


def test_exclude_group_narrows_after_group_selection(tmp_path: Path, source_files: Path) -> None:
    root, a, b, c = _three_groups(tmp_path, source_files)
    runner = rr.S3BackupAnalysisRunner(
        s3_backup_url=BACKUP_URL,
        output_root=tmp_path / "stage",
        spec=SPEC,
        exclude_groups=[b],
        s3_client=FakeS3Client(root),
        s3_mover=_RecordingMover(root),
    )
    assert [g.name for g in runner.groups()] == [a, c]


def test_excluding_every_selected_group_is_reported(tmp_path: Path, source_files: Path) -> None:
    root, a, _b, _c = _three_groups(tmp_path, source_files)
    runner = rr.S3BackupAnalysisRunner(
        s3_backup_url=BACKUP_URL,
        output_root=tmp_path / "stage",
        spec=SPEC,
        group=a,
        exclude_groups=[a],
        s3_client=FakeS3Client(root),
        s3_mover=_RecordingMover(root),
    )
    with pytest.raises(FileNotFoundError, match="excluded"):
        runner.groups()


# ---------------------------------------------------------------------------
# Local disk: unpublished_node_ids and the reap
# ---------------------------------------------------------------------------


class _ExplodingPipeline(_FakePipeline):
    """A pipeline that fails at ``launch()``, i.e. *after* the unit was staged.

    The download-failure fixtures above never get that far, so they cannot exercise
    the failed-unit reap: `analyze()` has no `StagedRun` to reap when `_fetch_one`
    is what raised.
    """

    def launch(self) -> None:
        raise RuntimeError("the pipeline exploded")


@pytest.fixture
def exploding_pipeline(monkeypatch: pytest.MonkeyPatch) -> type[_ExplodingPipeline]:
    _FakePipeline.instances.clear()
    monkeypatch.setattr(rr, "Pipeline", _ExplodingPipeline)
    return _ExplodingPipeline


def _publish(destination_root: Path, result: rr.RerunResult, *, withhold: tuple[str, ...] = ()) -> None:
    """Write what ``ScopeRerunS3AnalysisBackup`` would have written for ``result``.

    ``_FakePipeline`` runs no nodes, so a destination stays empty however successful
    ``analyze()`` looks -- which is precisely the fail-open case
    :meth:`S3BackupAnalysisRunner.unpublished_node_ids` exists to catch, and therefore
    also the reason the *verified* branch needs the destination populated by hand.
    One directory per uploading node id, named the way
    ``BaseS3Backup._build_backup_name`` names it.
    """
    assert result.analysis_url is not None
    prefix = result.analysis_url.split(f"s3://{BUCKET}/", 1)[1]
    for node_id in result.node_ids:
        if node_id in withhold:
            continue
        directory = destination_root / prefix / result.group_name / f"{node_id}-{result.group_name}"
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "summary.csv.tar.zst").write_bytes(b"published")


def test_unpublished_node_ids_reports_everything_when_there_is_no_destination(
    backup_root: Path, tmp_path: Path, fake_pipeline: type[_FakePipeline]
) -> None:
    """A run that publishes nowhere has published nothing -- so nothing is verified,
    and the analysis output is the only copy there is."""
    runner = _runner(backup_root, tmp_path)
    (result,) = runner.analyze()
    assert runner.unpublished_node_ids(result) == sorted(result.node_ids)


def test_unpublished_node_ids_is_empty_once_every_directory_is_present(
    backup_root: Path, tmp_path: Path, fake_pipeline: type[_FakePipeline]
) -> None:
    runner = _runner(backup_root, tmp_path, s3_analysis_url=ANALYSIS_URL)
    (result,) = runner.analyze()
    _publish(backup_root, result)
    assert runner.unpublished_node_ids(result) == []


def test_unpublished_node_ids_names_exactly_what_the_uploader_dropped(
    backup_root: Path, tmp_path: Path, fake_pipeline: type[_FakePipeline]
) -> None:
    """The failure this guards: ``ReferenceScheduler`` overwrites a node's ``FAILED``
    status with ``COMPLETED`` in the same loop body, and ``fails_system`` is ``False``
    here, so ``Pipeline.launch`` returns cleanly from a run that published a subset."""
    runner = _runner(backup_root, tmp_path, s3_analysis_url=ANALYSIS_URL)
    (result,) = runner.analyze()
    _publish(backup_root, result, withhold=("scope_trial_report",))
    assert runner.unpublished_node_ids(result) == ["scope_trial_report"]


def test_a_verified_unit_leaves_nothing_behind_but_the_output_root(
    backup_root: Path, tmp_path: Path, fake_pipeline: type[_FakePipeline]
) -> None:
    """The whole point: once the analysis is provably in S3, the tree goes.

    Two passes because ``_FakePipeline`` uploads nothing -- the first learns the key
    set, the second runs against a destination that already holds it. That second run
    needs ``allow_overwrite=True`` to get past the pre-flight guard, which also makes
    this the test of the documented presence-only degradation.
    """
    probe = _runner(backup_root, tmp_path / "probe", s3_analysis_url=ANALYSIS_URL, keep_local=True)
    (expected,) = probe.analyze()
    _publish(backup_root, expected)

    runner = _runner(backup_root, tmp_path / "real", s3_analysis_url=ANALYSIS_URL, allow_overwrite=True)
    (result,) = runner.analyze()

    assert result.published_verified is True
    assert result.local_removed is True
    assert result.freed_bytes > 0
    assert not result.cwd.exists()
    assert runner.output_root.is_dir(), "--out itself belongs to the caller"
    assert not list(runner.output_root.iterdir())


def test_a_verified_unit_is_evicted_from_the_staging_cache(
    backup_root: Path, tmp_path: Path, fake_pipeline: type[_FakePipeline]
) -> None:
    """A ``StagedRun`` whose ``__trials__`` is gone is a broken handle: neither
    ``stage_run_group`` nor ``ScopeRerunSource`` can use it again."""
    probe = _runner(backup_root, tmp_path / "probe", s3_analysis_url=ANALYSIS_URL, keep_local=True)
    (expected,) = probe.analyze()
    _publish(backup_root, expected)

    runner = _runner(backup_root, tmp_path / "real", s3_analysis_url=ANALYSIS_URL, allow_overwrite=True)
    runner.analyze()
    assert runner._staged == {}


def test_an_unverified_publication_drops_the_downloads_and_keeps_the_output(
    backup_root: Path, tmp_path: Path, fake_pipeline: type[_FakePipeline], caplog: pytest.LogCaptureFixture
) -> None:
    runner = _runner(backup_root, tmp_path, s3_analysis_url=ANALYSIS_URL)
    with caplog.at_level(logging.ERROR):
        (result,) = runner.analyze()

    assert result.published_verified is False
    assert result.local_removed is False
    assert result.cwd.is_dir(), "the unverified analysis output is the evidence"
    assert not (result.cwd / TRIALS_DIRNAME).exists()
    assert result.freed_bytes > 0
    assert "scope_trial_collect" in caplog.text


def test_publishing_nowhere_drops_the_downloads_and_keeps_the_only_copy(
    backup_root: Path, tmp_path: Path, fake_pipeline: type[_FakePipeline]
) -> None:
    runner = _runner(backup_root, tmp_path)
    (result,) = runner.analyze()

    assert result.local_removed is False
    assert result.cwd.is_dir()
    assert not (result.cwd / TRIALS_DIRNAME).exists()
    assert result.freed_bytes > 0


def test_a_unit_that_failed_after_staging_still_loses_its_downloads(
    backup_root: Path, tmp_path: Path, exploding_pipeline: type[_ExplodingPipeline]
) -> None:
    """A 72-unit sweep in which every failure keeps its payload is the disk problem
    all over again; the analysis output stays for debugging."""
    runner = _runner(backup_root, tmp_path, keep_going=True)
    assert runner.analyze() == []
    assert [f.unit for f in runner.failures] == [GROUP_NAME]

    cwd = tmp_path / "stage" / GROUP_NAME
    assert cwd.is_dir()
    assert not (cwd / TRIALS_DIRNAME).exists()


def test_a_fail_fast_unit_keeps_everything_for_the_operator_debugging_it(
    backup_root: Path, tmp_path: Path, exploding_pipeline: type[_ExplodingPipeline]
) -> None:
    """``keep_going=False`` re-raises, and the staged tree is the evidence."""
    runner = _runner(backup_root, tmp_path, keep_going=False)
    with pytest.raises(RuntimeError, match="exploded"):
        runner.analyze()
    assert (tmp_path / "stage" / GROUP_NAME / TRIALS_DIRNAME).is_dir()


class _FailedNodePipeline(_FakePipeline):
    """A launch that ends the way amberstudio's does when a worknode failed.

    ``BaseScheduler.launch`` runs the whole DAG, keeps the failed node ``FAILED`` and
    then raises ``PipelineRunError``; ``scheduler.failures`` is the ``FailureLedger``.
    ``failed_ids`` names the nodes to fail; ``uploader_status`` is what the S3 uploader
    ends with.
    """

    failed_ids: tuple[str, ...] = ()
    uploader_status: WorkNodeStatus = WorkNodeStatus.COMPLETED
    #: ``False``: only ``fails_system=False`` nodes failed, so ``launch`` returns (amberstudio#261).
    raises: bool = True

    def launch(self) -> None:
        super().launch()
        (flow,) = self.appended
        failures = []
        for node in self.get_node_map().values():
            if node.id in self.failed_ids:
                node.status = WorkNodeStatus.FAILED
                failures.append(_FakeNodeFailure(node.id))
        if flow.s3_analysis_node is not None:
            flow.s3_analysis_node.status = self.uploader_status
        self.scheduler = SimpleNamespace(failures=SimpleNamespace(failures=failures))
        if self.raises:
            raise PipelineRunError(f"Pipeline run failed: {len(failures)} worknodes failed")


class _FakeNodeFailure:
    def __init__(self, node_id: str) -> None:
        self.node_id = node_id

    def describe(self) -> str:
        return f"{self.node_id} on system '{SYSNAME}': RuntimeError: boom"


@pytest.fixture
def failed_node_pipeline(monkeypatch: pytest.MonkeyPatch) -> type[_FailedNodePipeline]:
    _FakePipeline.instances.clear()
    monkeypatch.setattr(rr, "Pipeline", _FailedNodePipeline)
    monkeypatch.setattr(_FailedNodePipeline, "failed_ids", ("scope_trial_collect",))
    monkeypatch.setattr(_FailedNodePipeline, "uploader_status", WorkNodeStatus.COMPLETED)
    return _FailedNodePipeline


def test_a_failed_analysis_node_with_a_completed_uploader_is_a_partial_unit(
    backup_root: Path, tmp_path: Path, failed_node_pipeline: type[_FailedNodePipeline]
) -> None:
    """A launch that raised (a fatal node failed too) with the uploader complete. The uploader still ran, so the unit is kept -- with the failure on it --
    rather than thrown away with everything it did publish."""
    runner = _runner(backup_root, tmp_path, s3_analysis_url=ANALYSIS_URL, keep_going=True)
    (result,) = runner.analyze()

    assert runner.failures == []
    assert result.launched is True
    assert result.uploader_completed is True
    assert result.node_failures == [f"scope_trial_collect on system '{SYSNAME}': RuntimeError: boom"]
    # Nothing was published by the fake, so the listing still keeps the output.
    assert result.published_verified is False
    assert result.cwd.is_dir()


def test_a_failed_uploader_fails_the_unit(
    backup_root: Path,
    tmp_path: Path,
    failed_node_pipeline: type[_FailedNodePipeline],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(_FailedNodePipeline, "uploader_status", WorkNodeStatus.CANCELLED)
    runner = _runner(backup_root, tmp_path, s3_analysis_url=ANALYSIS_URL, keep_going=True)
    assert runner.analyze() == []
    (failure,) = runner.failures
    assert failure.unit == GROUP_NAME
    assert failure.error.startswith("PipelineRunError")
    assert (tmp_path / "stage" / GROUP_NAME).is_dir()


def test_a_failed_uploader_re_raises_when_failing_fast(
    backup_root: Path,
    tmp_path: Path,
    failed_node_pipeline: type[_FailedNodePipeline],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(_FailedNodePipeline, "uploader_status", WorkNodeStatus.FAILED)
    runner = _runner(backup_root, tmp_path, s3_analysis_url=ANALYSIS_URL, keep_going=False)
    with pytest.raises(PipelineRunError):
        runner.analyze()


@pytest.mark.parametrize(
    ("uploader_status", "kept"), [(WorkNodeStatus.COMPLETED, True), (WorkNodeStatus.CANCELLED, False)]
)
def test_non_fatal_failures_are_read_from_the_ledger_when_launch_returns(
    backup_root: Path,
    tmp_path: Path,
    failed_node_pipeline: type[_FailedNodePipeline],
    monkeypatch: pytest.MonkeyPatch,
    uploader_status: WorkNodeStatus,
    kept: bool,
) -> None:
    """amberstudio#261: analysis failures alone end ``launch`` normally; the ledger still
    decides between a partial unit and a failed one."""
    monkeypatch.setattr(_FailedNodePipeline, "raises", False)
    monkeypatch.setattr(_FailedNodePipeline, "uploader_status", uploader_status)
    runner = _runner(backup_root, tmp_path, s3_analysis_url=ANALYSIS_URL, keep_going=True)
    results = runner.analyze()
    if kept:
        (result,) = results
        assert runner.failures == []
        assert result.node_failures == [f"scope_trial_collect on system '{SYSNAME}': RuntimeError: boom"]
    else:
        assert results == []
        (failure,) = runner.failures
        assert failure.error.startswith("PipelineRunError") and "uploader did not complete" in failure.error


def test_a_unit_without_an_uploader_keeps_its_partial_result(
    backup_root: Path, tmp_path: Path, failed_node_pipeline: type[_FailedNodePipeline]
) -> None:
    """No ``s3_analysis_url``: the output stays local whatever happens, so a failed
    node is reported on the result rather than discarding the rest."""
    runner = _runner(backup_root, tmp_path, keep_going=False)
    (result,) = runner.analyze()
    assert result.uploader_completed is False
    assert len(result.node_failures) == 1
    assert result.cwd.is_dir()


def test_the_reap_needs_a_completed_uploader_even_when_the_listing_is_complete(
    backup_root: Path, tmp_path: Path, fake_pipeline: type[_FakePipeline], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The listing alone is a presence check; an uploader that did not complete
    cannot vouch for what is there."""
    probe = _runner(backup_root, tmp_path / "probe", s3_analysis_url=ANALYSIS_URL, keep_local=True)
    (expected,) = probe.analyze()
    _publish(backup_root, expected)

    runner = _runner(backup_root, tmp_path / "real", s3_analysis_url=ANALYSIS_URL, allow_overwrite=True)
    monkeypatch.setattr(rr.S3BackupAnalysisRunner, "_uploader_completed", staticmethod(lambda pipeline, flow: False))
    (result,) = runner.analyze()

    assert result.published_verified is False
    assert result.local_removed is False
    assert result.cwd.is_dir()
    assert not (result.cwd / TRIALS_DIRNAME).exists()


def test_keep_local_reproduces_the_pre_reap_behaviour(
    backup_root: Path, tmp_path: Path, fake_pipeline: type[_FakePipeline]
) -> None:
    runner = _runner(backup_root, tmp_path, s3_analysis_url=ANALYSIS_URL, keep_local=True)
    (result,) = runner.analyze()

    assert result.local_removed is False
    assert result.freed_bytes == 0
    assert (result.cwd / TRIALS_DIRNAME).is_dir()
    assert list((result.cwd / TRIALS_DIRNAME).iterdir())
    assert runner._staged, "keep_local must leave a usable StagedRun behind"


def test_a_sweep_never_holds_two_units_of_downloads_at_once(
    tmp_path: Path, source_files: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The disk bound itself, asserted rather than inferred from the log.

    ``__trials__`` is observed from inside ``launch()``, i.e. at the one moment each
    unit's payload is fully staged. Every observation must see exactly one unit's --
    which is what "one group/partition at a time" means on disk.
    """
    root, a, b, c = _three_groups(tmp_path, source_files)
    output_root = tmp_path / "stage"
    observed: list[list[str]] = []

    class _ObservingPipeline(_FakePipeline):
        def launch(self) -> None:
            super().launch()
            observed.append(sorted(p.name for p in output_root.glob(f"*/{TRIALS_DIRNAME}/*")))

    _FakePipeline.instances.clear()
    monkeypatch.setattr(rr, "Pipeline", _ObservingPipeline)

    runner = rr.S3BackupAnalysisRunner(
        s3_backup_url=BACKUP_URL,
        output_root=output_root,
        spec=SPEC,
        s3_client=FakeS3Client(root),
        s3_mover=_RecordingMover(root),
    )
    assert [r.group_name for r in runner.analyze()] == [a, b, c]
    assert observed == [["t0_complex"]] * 3, observed


def test_the_group_directory_is_pruned_only_after_its_last_partition(
    cbfe_backup_root: Path, tmp_path: Path, fake_pipeline: type[_FakePipeline]
) -> None:
    """Three partitions share ``<out>/<group>/``, so the first two reaps must not
    prune it out from under the third."""
    probe = _cbfe_runner(cbfe_backup_root, tmp_path / "probe", s3_analysis_url=ANALYSIS_URL, keep_local=True)
    for expected in probe.analyze():
        _publish(cbfe_backup_root, expected)

    runner = _cbfe_runner(cbfe_backup_root, tmp_path / "real", s3_analysis_url=ANALYSIS_URL, allow_overwrite=True)
    results = runner.analyze()

    assert len(results) == 3
    assert all(r.local_removed for r in results), [r.unit_key for r in results if not r.local_removed]
    assert not (runner.output_root / GROUP_NAME).exists()
    assert runner.output_root.is_dir()
    assert not list(runner.output_root.iterdir())
