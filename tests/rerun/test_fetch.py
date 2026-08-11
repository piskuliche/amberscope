"""Download planning, execution, the K6 post-condition, and single-file extraction."""

from __future__ import annotations

from pathlib import Path

import pytest
from amberstudio.artifacts import Remlog

from amberscope.rerun import fetch
from amberscope.rerun.index import BackupObject, build_index, index_backup_url
from amberscope.rerun.keys import ROLE_BULK, ROLE_ENDPOINT, ROLE_RESTART

from tests.rerun._backup_harness import (
    BUCKET,
    GROUP_NAME,
    LAMBDAS,
    PREFIX,
    SYSNAME,
    FakeS3Client,
    FakeS3Mover,
    write_multi_file_archive,
    write_single_file_archive,
)


def _group(s3_client: FakeS3Client):
    return index_backup_url(s3_client, f"s3://{BUCKET}/{PREFIX}")


# ---------------------------------------------------------------------------
# Role selection
# ---------------------------------------------------------------------------


def test_roles_for_always_includes_the_bulk_node() -> None:
    """The bulk node is the only source of the topology, reference and remlog."""
    assert fetch.roles_for() == (ROLE_BULK, ROLE_ENDPOINT)
    assert fetch.roles_for(need_trajectories=False) == (ROLE_BULK,)
    assert fetch.roles_for(need_restarts=True) == (ROLE_BULK, ROLE_ENDPOINT, ROLE_RESTART)


def test_a_rem_only_plan_contains_no_trajectory(s3_client: FakeS3Client, tmp_path: Path) -> None:
    """A replica-exchange rerun needs the remlog, not gigabytes of ``.nc``."""
    index = _group(s3_client)
    group = index.only_group()
    plan = fetch.build_download_plan(
        group.select(roles=fetch.roles_for(need_trajectories=False)),
        index=index,
        dest_root=tmp_path / "__trials__",
    )
    assert plan
    assert not any(item.key.endswith(".nc") for item in plan)
    assert any(item.local_path.name.startswith(f"remd_{SYSNAME}.log") for item in plan)


def test_the_restart_node_is_not_fetched_by_default(s3_client: FakeS3Client, tmp_path: Path) -> None:
    """K7: the bulk node already carries a full per-lambda ``.rst7`` set.

    Both node directories hold ``complex_<sys>_<lambda>.rst7``, and both stage into
    one trial directory, so fetching both would have one silently overwrite the other.
    """
    index = _group(s3_client)
    plan = fetch.build_download_plan(
        index.only_group().select(roles=fetch.roles_for()),
        index=index,
        dest_root=tmp_path / "__trials__",
    )
    assert all(item.role != ROLE_RESTART for item in plan)
    # The restarts still arrive -- via the bulk node.
    assert sum(item.local_path.name.endswith(".rst7.tar.zst") for item in plan) == 2 * (len(LAMBDAS) + 1)


def test_a_basename_collision_is_refused_rather_than_silently_resolved(tmp_path: Path) -> None:
    keys = [
        f"{PREFIX}/{GROUP_NAME}/t0_complex-{GROUP_NAME}/complex_{SYSNAME}_0.00000.rst7.tar.zst",
        f"{PREFIX}/{GROUP_NAME}/t0_complex_equil2_rst7-{GROUP_NAME}/complex_{SYSNAME}_0.00000.rst7.tar.zst",
    ]
    index = build_index([BackupObject(k, 1) for k in keys], bucket=BUCKET, prefix=PREFIX)
    with pytest.raises(ValueError, match="both stage to"):
        fetch.build_download_plan(index.only_group().select(), index=index, dest_root=tmp_path / "__trials__")


def test_every_role_of_one_trial_stages_into_one_directory(s3_client: FakeS3Client, tmp_path: Path) -> None:
    index = _group(s3_client)
    plan = fetch.build_download_plan(
        index.only_group().select(roles=fetch.roles_for()),
        index=index,
        dest_root=tmp_path / "__trials__",
    )
    assert {d.name for d in plan.trial_dirs} == {"t0_complex", "t1_complex"}
    assert {item.local_path.parent.name for item in plan.for_trial(0, "complex")} == {"t0_complex"}


def test_the_plan_is_deterministic_and_costed(s3_client: FakeS3Client, tmp_path: Path) -> None:
    index = _group(s3_client)
    nodes = index.only_group().select(roles=fetch.roles_for())
    first = fetch.build_download_plan(nodes, index=index, dest_root=tmp_path / "a")
    second = fetch.build_download_plan(nodes, index=index, dest_root=tmp_path / "a")
    assert [i.key for i in first] == [i.key for i in second]
    assert first.total_bytes > 0
    assert "object(s)" in first.describe()


# ---------------------------------------------------------------------------
# Execution and the post-condition
# ---------------------------------------------------------------------------


def _plan(s3_client: FakeS3Client, tmp_path: Path):
    index = _group(s3_client)
    return index, fetch.build_download_plan(
        index.only_group().select(roles=fetch.roles_for()),
        index=index,
        dest_root=tmp_path / "__trials__",
    )


def test_running_a_plan_downloads_every_object_by_its_full_key(
    s3_client: FakeS3Client, s3_mover: FakeS3Mover, tmp_path: Path
) -> None:
    """Full keys send ``S3Mover.download`` down its single-file branch.

    The prefix branch is where the fail-open ``include``/``exclude`` filtering lives.
    """
    _index, plan = _plan(s3_client, tmp_path)
    paths = fetch.run_download_plan(plan, s3_mover)
    assert len(paths) == len(plan)
    assert all(path.is_file() for path in paths)
    assert [remote for remote, _local in s3_mover.calls] == [item.url for item in plan]
    assert all(not remote.endswith("/") for remote, _ in s3_mover.calls)


def test_a_silently_empty_download_is_caught_by_the_post_condition(
    s3_client: FakeS3Client, backup_root: Path, tmp_path: Path
) -> None:
    """K6: ``S3Mover`` reports success on a filtered download that transferred nothing."""
    _index, plan = _plan(s3_client, tmp_path)
    mover = FakeS3Mover(backup_root, drop=(".nc",))
    with pytest.raises(fetch.IncompleteDownloadError, match="missing"):
        fetch.run_download_plan(plan, mover)


def test_a_zero_byte_arrival_is_also_caught(s3_client: FakeS3Client, backup_root: Path, tmp_path: Path) -> None:
    _index, plan = _plan(s3_client, tmp_path)
    mover = FakeS3Mover(backup_root, truncate=("remd_",))
    with pytest.raises(fetch.IncompleteDownloadError, match="empty"):
        fetch.run_download_plan(plan, mover)


def test_a_dry_run_touches_nothing(s3_client: FakeS3Client, s3_mover: FakeS3Mover, tmp_path: Path) -> None:
    _index, plan = _plan(s3_client, tmp_path)
    paths = fetch.run_download_plan(plan, s3_mover, dry_run=True)
    assert s3_mover.calls == []
    assert not any(path.exists() for path in paths)


# ---------------------------------------------------------------------------
# Single-file extraction
# ---------------------------------------------------------------------------


def test_extract_single_unwraps_the_flat_archive(tmp_path: Path, source_files: Path) -> None:
    archive = tmp_path / f"remd_{SYSNAME}.log.tar.zst"
    write_single_file_archive(source_files / f"remd_{SYSNAME}.log", archive)
    extracted = fetch.extract_single(archive)
    assert extracted.name == f"remd_{SYSNAME}.log"
    assert extracted.read_text().startswith("# Replica Exchange log")
    assert not archive.exists(), "the wrapper must not survive next to its member"


def test_the_decompressed_remlog_is_a_valid_remlog(tmp_path: Path, source_files: Path) -> None:
    """K4: ``Remlog._check_file`` compares ``filepath.suffix``.

    ``Path("remd_x.log.tar.zst").suffix`` is ``".zst"``, so the compressed object can
    never be a ``Remlog``. Decompressing is not an optimization, it is the requirement.
    """
    archive = tmp_path / f"remd_{SYSNAME}.log.tar.zst"
    write_single_file_archive(source_files / f"remd_{SYSNAME}.log", archive)
    assert Path(archive).suffix == ".zst"
    extracted = fetch.extract_single(archive)
    assert Remlog(extracted).filepath == extracted


def test_extract_single_keeps_the_archive_when_asked(tmp_path: Path, source_files: Path) -> None:
    archive = tmp_path / "lambda.sch.tar.zst"
    write_single_file_archive(source_files / "lambda.sch", archive)
    out = tmp_path / "out"
    extracted = fetch.extract_single(archive, out, remove_archive=False)
    assert extracted == out / "lambda.sch"
    assert archive.exists()


def test_a_multi_member_archive_is_rejected(tmp_path: Path, source_files: Path) -> None:
    """S3Backup writes single-file wrappers; more than one means the layout changed."""
    archive = tmp_path / "bundle.tar.zst"
    write_multi_file_archive([source_files / "lambda.sch", source_files / "rest.in"], archive)
    with pytest.raises(ValueError, match="Expected exactly one file"):
        fetch.extract_single(archive)


def test_a_non_archive_is_rejected(tmp_path: Path) -> None:
    plain = tmp_path / "complex.nc"
    plain.write_bytes(b"CDF")
    with pytest.raises(ValueError, match="Not a single-file backup archive"):
        fetch.extract_single(plain)


def test_extract_downloads_passes_raw_files_through(tmp_path: Path, source_files: Path) -> None:
    archive = tmp_path / "lambda.sch.tar.zst"
    write_single_file_archive(source_files / "lambda.sch", archive)
    raw = tmp_path / f"complex_{SYSNAME}_0.00000.nc"
    raw.write_bytes(b"CDF")
    out = fetch.extract_downloads([archive, raw])
    assert [p.name for p in out] == ["lambda.sch", f"complex_{SYSNAME}_0.00000.nc"]
