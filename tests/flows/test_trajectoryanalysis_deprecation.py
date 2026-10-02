"""Every silent failure path in the legacy tar runners, made loud.

The classes still work on backups written before amberstudio ``b3f1506``
("S3Backup: don't tar files", 2026-06-30). What changed is that a *modern* backup --
on which they used to find zero trials and return ``[]`` -- now raises.

The pre-existing suite in ``test_trajectoryanalysis_s3.py`` builds single top-level
``.tar`` archives with no >=2-component key structure, so the fingerprint never fires
there and those 12 tests keep passing untouched.
"""

from __future__ import annotations

import io
import tarfile
from pathlib import Path
from typing import Any

import pytest

from amberscope.flows import trajectoryanalysis as ta

from tests._s3_fakes import filter_keys

pytestmark = pytest.mark.filterwarnings("ignore::DeprecationWarning")

GROUP = "jmc28-a1b2c3d4-2026-06-30"
LEGACY_KEYS = ["results/systemA_backup.tar", "results/systemB_backup.tar.zst"]
MODERN_KEYS = [
    f"results/{GROUP}/t1_complex-{GROUP}/complex_jmc28.parm7.tar.zst",
    f"results/{GROUP}/t1_complex_trajs-{GROUP}/complex_jmc28_0.00000.nc",
    f"results/{GROUP}/run-s3backup_abfeproduction-{GROUP}.py",
]


class _FakeS3URL:
    def __init__(self, bucket: str, key: str, full_url: str):
        self.bucket = bucket
        self.key = key
        self.full_url = full_url

    @classmethod
    def parse(cls, value: str) -> "_FakeS3URL":
        assert value.startswith("s3://")
        bucket, key = value[5:].split("/", 1)
        return cls(bucket=bucket, key=key, full_url=value)


class _FakePaginator:
    def __init__(self, keys: list[str]):
        self._keys = keys

    def paginate(self, Bucket: str, Prefix: str):  # noqa: N803
        del Bucket
        yield {"Contents": [{"Key": key} for key in self._keys if key.startswith(Prefix)]}


class _FakeS3Client:
    def __init__(self, keys: list[str]):
        self._keys = keys

    def get_paginator(self, name: str) -> _FakePaginator:
        assert name == "list_objects_v2"
        return _FakePaginator(self._keys)


class _FakeS3Mover:
    def __init__(self, keys: list[str]) -> None:
        self.s3_client = _FakeS3Client(keys)

    def download(self, *args: Any, **kwargs: Any) -> None:  # pragma: no cover - never reached
        raise AssertionError("the listing should have aborted before any download")

    def list_keys(self, remote_prefix: Any, logger: Any = None) -> list[str]:
        """``S3Mover.list_keys`` over the same keys the fake client lists."""
        del logger
        return filter_keys(self.s3_client._keys, remote_prefix)


@pytest.fixture(autouse=True)
def _fake_s3(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ta, "S3URL", _FakeS3URL)
    monkeypatch.setattr(ta, "S3Mover", object())


def _zeke_runner(tmp_path: Path, keys: list[str], **kwargs: Any) -> ta.S3TarZekeAnalysisRunner:
    return ta.S3TarZekeAnalysisRunner(
        s3_url="s3://bucket/results",
        output_root=tmp_path / "out",
        s3_mover=_FakeS3Mover(keys),
        **kwargs,
    )


def _apo_runner(tmp_path: Path, keys: list[str], **kwargs: Any) -> ta.S3TarApoProteinRMSDRunner:
    return ta.S3TarApoProteinRMSDRunner(
        s3_url="s3://bucket/results",
        output_root=tmp_path / "out",
        binding_site_rmsd_selection="protein and around 5 resname LIG",
        s3_mover=_FakeS3Mover(keys),
        **kwargs,
    )


# ---------------------------------------------------------------------------
# DeprecationWarning
# ---------------------------------------------------------------------------


def test_every_runner_warns_on_construction(tmp_path: Path) -> None:
    with pytest.warns(DeprecationWarning, match="b3f1506"):
        _zeke_runner(tmp_path, LEGACY_KEYS)
    with pytest.warns(DeprecationWarning, match="scopererun"):
        _apo_runner(tmp_path, LEGACY_KEYS)
    with pytest.warns(DeprecationWarning, match="2026-06-30"):
        ta.TarApoProteinRMSDRunner(
            archive_paths=[],
            output_root=tmp_path / "out",
            binding_site_rmsd_selection="protein",
        )


def test_the_s3_apo_runner_warns_exactly_once(tmp_path: Path) -> None:
    """It subclasses ``TarApoProteinRMSDRunner``, whose ``__init__`` also warns."""
    with pytest.warns(DeprecationWarning) as record:
        _apo_runner(tmp_path, LEGACY_KEYS)
    assert sum(issubclass(w.category, DeprecationWarning) for w in record) == 1


def test_the_module_documents_the_cutoff_and_the_replacement() -> None:
    module_doc = ta.__doc__ or ""
    assert "b3f1506" in module_doc
    assert "2026-06-30" in module_doc
    assert "scopererun" in module_doc
    for cls in (ta.S3TarZekeAnalysisRunner, ta.TarApoProteinRMSDRunner, ta.S3TarApoProteinRMSDRunner):
        assert ".. deprecated::" in (cls.__doc__ or ""), cls.__name__


# ---------------------------------------------------------------------------
# The modern-layout fingerprint
# ---------------------------------------------------------------------------


def test_a_modern_backup_tree_raises_instead_of_returning_nothing(tmp_path: Path) -> None:
    """The exact regression: ``.tar.zst`` still matches, because the modern tree's
    *single-file wrappers* all end in ``.tar.zst``. They were listed, downloaded,
    opened, and found to hold no trials -- with no error."""
    runner = _zeke_runner(tmp_path, MODERN_KEYS)
    with pytest.raises(ta.LegacyBackupLayoutError) as excinfo:
        runner.run()
    message = str(excinfo.value)
    assert "b3f1506" in message
    assert "scopererun" in message
    assert "assume_legacy_layout=True" in message


def test_the_apo_runner_refuses_a_modern_tree_too(tmp_path: Path) -> None:
    with pytest.raises(ta.LegacyBackupLayoutError):
        _apo_runner(tmp_path, MODERN_KEYS).run()


def test_a_legacy_prefix_is_not_a_false_positive(tmp_path: Path) -> None:
    """One top-level archive per run: exactly what the pre-existing suite builds."""
    assert _zeke_runner(tmp_path, LEGACY_KEYS)._list_archive_urls() == [
        "s3://bucket/results/systemA_backup.tar",
        "s3://bucket/results/systemB_backup.tar.zst",
    ]


def test_a_dotted_legacy_archive_name_is_not_a_false_positive(tmp_path: Path) -> None:
    """The check is structural, so ``foo.v2.tar.zst`` cannot trip it."""
    keys = ["results/foo.v2.tar.zst"]
    assert _zeke_runner(tmp_path, keys)._list_archive_urls() == ["s3://bucket/results/foo.v2.tar.zst"]


def test_assume_legacy_layout_is_the_escape_hatch(tmp_path: Path) -> None:
    runner = _zeke_runner(tmp_path, MODERN_KEYS, assume_legacy_layout=True)
    assert runner._list_archive_urls() == [
        f"s3://bucket/results/{GROUP}/t1_complex-{GROUP}/complex_jmc28.parm7.tar.zst"
    ]


# ---------------------------------------------------------------------------
# Empty listings
# ---------------------------------------------------------------------------


def test_an_empty_listing_raises_file_not_found(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError, match="No objects found"):
        _zeke_runner(tmp_path, [])._list_archive_urls()
    with pytest.raises(FileNotFoundError, match="No objects found"):
        _apo_runner(tmp_path, [])._list_archive_urls()


# ---------------------------------------------------------------------------
# Empty trial_members
# ---------------------------------------------------------------------------


def _flat_archive(path: Path) -> Path:
    """A modern single-file wrapper: flat, so ``len(parts) >= 2`` never holds."""
    with tarfile.open(path, mode="w") as archive:
        payload = b"parm7"
        info = tarfile.TarInfo(name="complex_jmc28.parm7")
        info.size = len(payload)
        archive.addfile(info, io.BytesIO(payload))
    return path


def test_an_archive_with_no_trial_members_raises_quoting_them(tmp_path: Path) -> None:
    archive = _flat_archive(tmp_path / "flat.tar")
    runner = _zeke_runner(tmp_path, LEGACY_KEYS)
    with runner._open_archive(archive) as opened:
        members = runner._discover_trial_members(opened)
        assert members == {}, "the historical behaviour: nothing found, no error"
        with pytest.raises(ta.LegacyBackupLayoutError) as excinfo:
            ta._require_trial_members(members, opened.getnames(), label="flat")
    message = str(excinfo.value)
    assert "complex_jmc28.parm7" in message
    assert "scopererun" in message


def test_the_member_list_is_truncated_to_ten(tmp_path: Path) -> None:
    names = [f"member_{i}.txt" for i in range(25)]
    with pytest.raises(ta.LegacyBackupLayoutError) as excinfo:
        ta._require_trial_members({}, names, label="big")
    message = str(excinfo.value)
    assert "member_9.txt" in message
    assert "member_10.txt" not in message
    assert "and 15 more" in message


def test_a_populated_archive_passes_the_check() -> None:
    ta._require_trial_members({1: {"topology": ["a"], "trajectory": ["b"]}}, ["a", "b"], label="ok")


# ---------------------------------------------------------------------------
# strict_trials
# ---------------------------------------------------------------------------


def test_strict_trials_defaults_to_true_on_every_runner(tmp_path: Path) -> None:
    assert _zeke_runner(tmp_path, LEGACY_KEYS).strict_trials is True
    assert _apo_runner(tmp_path, LEGACY_KEYS).strict_trials is True
    assert (
        ta.TarApoProteinRMSDRunner(
            archive_paths=[],
            output_root=tmp_path / "out",
            binding_site_rmsd_selection="protein",
        ).strict_trials
        is True
    )


def test_a_trial_missing_members_raises_under_strict_trials(tmp_path: Path) -> None:
    runner = _zeke_runner(tmp_path, LEGACY_KEYS)
    with pytest.raises(ta.LegacyBackupLayoutError, match="strict_trials=False"):
        runner._run_trial_from_archive(
            archive=None,  # type: ignore[arg-type]  # never reached: the guard fires first
            archive_label="systemA_backup",
            archive_root=tmp_path / "out",
            trial_number=1,
            member_table={"topology": [], "trajectory": []},
        )


def test_strict_trials_false_restores_the_warn_and_skip(tmp_path: Path) -> None:
    runner = _zeke_runner(tmp_path, LEGACY_KEYS, strict_trials=False)
    assert (
        runner._run_trial_from_archive(
            archive=None,  # type: ignore[arg-type]  # never reached: the trial is skipped
            archive_label="systemA_backup",
            archive_root=tmp_path / "out",
            trial_number=1,
            member_table={"topology": [], "trajectory": []},
        )
        is None
    )


# ---------------------------------------------------------------------------
# _log
# ---------------------------------------------------------------------------


def test_log_falls_back_to_the_module_logger(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    """``logger`` defaults to ``None``, and the original ``_log`` returned immediately
    in that case -- which is why the 'skipping trial' warnings were invisible."""
    runner = _zeke_runner(tmp_path, LEGACY_KEYS)
    assert runner.logger is None
    with caplog.at_level("WARNING", logger="amberscope.flows.trajectoryanalysis"):
        runner._log("warning", "something worth seeing")
    assert any("something worth seeing" in record.message for record in caplog.records)


def test_an_explicit_logger_still_wins(tmp_path: Path) -> None:
    class _Recorder:
        def __init__(self) -> None:
            self.messages: list[str] = []

        def warning(self, message: str) -> None:
            self.messages.append(message)

    recorder = _Recorder()
    runner = _zeke_runner(tmp_path, LEGACY_KEYS, logger=recorder)
    runner._log("warning", "routed")
    assert recorder.messages == ["routed"]


# ---------------------------------------------------------------------------
# The extracted helper
# ---------------------------------------------------------------------------


def test_close_pipeline_loggers_still_delegates() -> None:
    """``test_trajectoryanalysis_s3.py`` calls this staticmethod directly."""
    from amberscope.rerun.runner import close_pipeline_loggers

    import inspect

    # Still a staticmethod taking the pipeline: that is the seam the pre-existing
    # suite calls, and it must keep the same shape.
    assert isinstance(inspect.getattr_static(ta.S3TarZekeAnalysisRunner, "_close_pipeline_loggers"), staticmethod)
    assert list(inspect.signature(ta.S3TarZekeAnalysisRunner._close_pipeline_loggers).parameters) == ["pipeline"]
    # And the implementation now lives in one place.
    assert close_pipeline_loggers.__module__ == "amberscope.rerun.runner"
    assert "close_pipeline_loggers" in inspect.getsource(ta.S3TarZekeAnalysisRunner._close_pipeline_loggers)
