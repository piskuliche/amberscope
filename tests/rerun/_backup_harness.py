"""Fakes and a synthetic ``S3Backup`` tree builder for the ``amberscope.rerun`` tests.

Nothing here touches boto3 or the network, and nothing reads amberstudio's benchmark
fixtures -- the backup is synthesized from scratch so these tests run in the default
pytest sequence.

The tree reproduces the post-``b3f1506`` layout exactly: ``.nc`` copied raw,
everything else wrapped in a *single-file* ``.tar.zst`` with a flat ``arcname``.
"""

from __future__ import annotations

import shutil
import tarfile
from pathlib import Path
from typing import Any, Iterator

import zstandard as zstd

from tests._s3_fakes import filter_keys, keys_under_root

SYSNAME = "jmc28"
UNIQUE_HASH = "a1b2c3d4"
DATE = "2026-06-30"
GROUP_NAME = f"{SYSNAME}-{UNIQUE_HASH}-{DATE}"
BUCKET = "test-bucket"
PREFIX = "backup"
FLOW_NAME = "abfeproduction"
LAMBDAS = ("0.00000", "1.00000")


def write_single_file_archive(source: Path, destination: Path) -> None:
    """Wrap ``source`` the way ``BaseS3Backup._write_zstd`` does."""
    destination.parent.mkdir(parents=True, exist_ok=True)
    cctx = zstd.ZstdCompressor(level=1)
    with open(destination, "wb") as out:
        with cctx.stream_writer(out) as compressor:
            with tarfile.open(fileobj=compressor, mode="w") as tar:
                tar.add(source, arcname=source.name)


def write_multi_file_archive(sources: list[Path], destination: Path) -> None:
    """A deliberately non-conforming archive, for the rejection test."""
    destination.parent.mkdir(parents=True, exist_ok=True)
    cctx = zstd.ZstdCompressor(level=1)
    with open(destination, "wb") as out:
        with cctx.stream_writer(out) as compressor:
            with tarfile.open(fileobj=compressor, mode="w") as tar:
                for source in sources:
                    tar.add(source, arcname=source.name)


def bulk_files(sysname: str = SYSNAME, *, prefix: str = "complex") -> dict[str, str]:
    """Filename -> content for one trial's "out" filter node.

    Mirrors what ``Filter(artifact_types=(BaseTrajectoryStatesFile, RunConfigFile),
    in_or_out="out")`` passes to the uploader: everything a ``LambdaMDRun`` emitted
    except the trajectories.

    Parameters
    ----------
    sysname : str
    prefix : str, default ``"complex"``
        The artifact-class filename prefix -- ``"complex"`` or ``"binder"``, i.e.
        :func:`~amberscope.rerun.keys.env_for_leg`'s return value.  Every default
        caller in this module is a ``complex``-leg fixture, so the default
        reproduces exactly what every existing test built before this parameter
        existed.  A ``binder_src``/``binder_dst`` fixture must pass ``"binder"``, or
        staging fails at ``assert_candidate_class`` -- the artifact registry has no
        ``Binder*`` candidate for a ``complex_``-prefixed filename (and vice versa).
        The reference restart follows the same rule with an extra ``ref`` token
        (``f"{prefix}ref_{sysname}.rst7"``): ``BinderLigandReferenceRestart.prefix``
        is ``"binderref"``, ``ComplexProteinLigandReferenceRestart.prefix`` is
        ``"complexref"``.  The remlog is prefix-independent (``Remlog.prefix`` is
        always ``"remd"``, both legs).
    """
    files: dict[str, str] = {
        f"{prefix}_{sysname}.parm7": "%VERSION fake topology\n",
        f"{prefix}ref_{sysname}.rst7": "reference\n  3\n",
        f"remd_{sysname}.log": "# Replica Exchange log\n",
        "lambda.sch": "0.00000\n1.00000\n",
        f"{sysname}.groupfile": "-O -i x.mdin\n",
        "rest.in": "&rst iat=1,2 /\n",
    }
    for clambda in LAMBDAS:
        files[f"{prefix}_{sysname}_{clambda}.rst7"] = f"restart {clambda}\n  3\n"
        # `BaseMdoutStates(check=True)` greps for this marker; a live run always has it.
        files[f"{prefix}_{sysname}_{clambda}.mdout"] = f"mdout {clambda}\n|  Total wall time:  12\n"
        files[f"LambdaMDRun_{clambda}.mdin"] = f"&cntrl clambda={clambda} /\n"
    return files


def write_source_files(directory: Path, sysname: str = SYSNAME, *, prefix: str = "complex") -> Path:
    """Write the uncompressed originals every backup node is built from.

    See :func:`bulk_files` for ``prefix``.
    """
    directory.mkdir(parents=True, exist_ok=True)
    for name, content in bulk_files(sysname, prefix=prefix).items():
        (directory / name).write_text(content, encoding="utf-8")
    for clambda in LAMBDAS:
        (directory / f"{prefix}_{sysname}_{clambda}.nc").write_bytes(b"CDF\x01fake-trajectory")
    return directory


def build_backup_tree(
    root: Path,
    source: Path,
    *,
    trials: tuple[int, ...] = (0, 1),
    legs: tuple[str, ...] = ("complex",),
    group_name: str = GROUP_NAME,
    prefix: str = PREFIX,
    sysname: str = SYSNAME,
    include_script: bool = True,
    include_restart_node: bool = True,
) -> Path:
    """Materialize a modern backup tree under ``root`` (a stand-in for a bucket).

    Returns the run-group directory.
    """
    group_dir = root / prefix / group_name
    for leg in legs:
        for trial in trials:
            bulk = group_dir / f"t{trial}_{leg}-{group_name}"
            for name in bulk_files(sysname):
                write_single_file_archive(source / name, bulk / f"{name}.tar.zst")

            endpoint = group_dir / f"t{trial}_{leg}_trajs-{group_name}"
            endpoint.mkdir(parents=True, exist_ok=True)
            for clambda in LAMBDAS:
                name = f"complex_{sysname}_{clambda}.nc"
                shutil.copy2(source / name, endpoint / name)

            if include_restart_node:
                restart = group_dir / f"t{trial}_{leg}_equil2_rst7-{group_name}"
                for clambda in LAMBDAS:
                    name = f"complex_{sysname}_{clambda}.rst7"
                    write_single_file_archive(source / name, restart / f"{name}.tar.zst")

    if include_script:
        script = group_dir / f"run-s3backup_{FLOW_NAME}-{group_name}.py"
        script.write_text("# captured invocation script\n", encoding="utf-8")
    return group_dir


#: A CBFE (opt-)production flow name, for the convention-A node ids below.
CBFE_FLOW_NAME = "cbfeoptproduction"

#: The three legs a real CBFE campaign edge carries -- one dual-topology
#: (``complex``, both ligands) and two single-ligand ones.
CBFE_LEGS: tuple[str, ...] = ("complex", "binder_src", "binder_dst")


def build_cbfe_backup_tree(
    root: Path,
    source_root: Path,
    *,
    trials: tuple[int, ...] = (0,),
    legs: tuple[str, ...] = CBFE_LEGS,
    group_name: str = GROUP_NAME,
    prefix: str = PREFIX,
    sysname: str = SYSNAME,
    flow_name: str = CBFE_FLOW_NAME,
    include_script: bool = True,
) -> Path:
    """Materialize a **convention-A** (CBFE) backup tree under ``root``.

    ``build_backup_tree`` above writes convention-B node ids
    (``t{trial}_{leg}[-{group}]``), whose leg alternation
    (:data:`~amberscope.rerun.keys.CONVENTION_B_RE`) is only ``complex|binder`` --
    it has no ``binder_src``/``binder_dst`` branch at all. A CBFE-shaped tree needs
    the *other* grammar, :data:`~amberscope.rerun.keys.CONVENTION_A_RE`, which
    carries the leg **and** the flow name in the node id:

    - the "out" filter (topology, restarts, remlog, ``.mdout``, ...):
      ``filterout_{leg}_trajs_backup_t{trial}_{flow_name}``
    - the endpoint filter (the per-lambda ``.nc`` trajectories):
      ``endpoint_{leg}filter_t{trial}_{flow_name}``

    No dedicated restart node is written (:data:`~amberscope.rerun.keys.ROLE_RESTART`
    is off by default in :func:`~amberscope.rerun.fetch.roles_for`, same as
    :func:`build_backup_tree`).

    Unlike :func:`build_backup_tree` -- whose fixed ``complex_``-prefixed content
    is a documented harness limitation for a ``binder`` leg
    (``tests/rerun/test_runner.py::test_a_legs_only_filter_takes_the_wanted_pairs_branch``) --
    this builder writes each leg its **own** source tree, prefixed for the
    artifact class :func:`~amberscope.rerun.keys.env_for_leg` actually resolves it
    to (``complex`` or ``binder``; see :func:`bulk_files`). So content built here
    stages all the way through :func:`~amberscope.rerun.stage.stage_run_group`,
    which a shared ``complex_``-prefixed source cannot for ``binder_src`` /
    ``binder_dst``.

    Parameters
    ----------
    root : Path
        Stand-in for a bucket.
    source_root : Path
        Scratch directory; one leg-prefixed source subdirectory is written under
        it per leg (``source_root/<leg>/``).
    trials : tuple[int, ...], default ``(0,)``
    legs : tuple[str, ...], default :data:`CBFE_LEGS`
    group_name, prefix, sysname : str
    flow_name : str, default :data:`CBFE_FLOW_NAME`
        Embedded in every node id, so it needs no captured-script recovery --
        convention A resolves it in-band (``FlowName(..., FLOW_NAME_FROM_NODE_ID)``).
    include_script : bool, default True
        Also write the bare captured-script object, named the way a real
        ``optcbfetims`` capture is (``amberscope_plans/scopererun-campaign-sweep-26-08-14.md``).

    Returns
    -------
    Path
        The run-group directory.
    """
    from amberscope.rerun.keys import env_for_leg

    group_dir = root / prefix / group_name
    for leg in legs:
        env = env_for_leg(leg)
        source = write_source_files(source_root / leg, sysname, prefix=env)
        for trial in trials:
            bulk = group_dir / f"filterout_{leg}_trajs_backup_t{trial}_{flow_name}-{group_name}"
            for name in bulk_files(sysname, prefix=env):
                write_single_file_archive(source / name, bulk / f"{name}.tar.zst")

            endpoint = group_dir / f"endpoint_{leg}filter_t{trial}_{flow_name}-{group_name}"
            endpoint.mkdir(parents=True, exist_ok=True)
            for clambda in LAMBDAS:
                name = f"{env}_{sysname}_{clambda}.nc"
                shutil.copy2(source / name, endpoint / name)

    if include_script:
        script = group_dir / f"optcbfetims-s3backup_{flow_name}-{group_name}.py"
        script.write_text("# captured invocation script\n", encoding="utf-8")
    return group_dir


class FakeS3Client:
    """A ``list_objects_v2`` paginator backed by a directory tree.

    Yields ``Size`` and ``LastModified`` alongside ``Key``, matching what boto3
    returns -- :class:`amberscope.rerun.index.BackupObject` carries both.
    """

    def __init__(self, root: Path) -> None:
        self.root = Path(root)

    def get_paginator(self, name: str) -> "FakeS3Client":
        assert name == "list_objects_v2"
        return self

    def paginate(self, Bucket: str, Prefix: str) -> Iterator[dict[str, Any]]:  # noqa: N803
        del Bucket
        contents = []
        for path in sorted(self.root.rglob("*")):
            if not path.is_file():
                continue
            key = path.relative_to(self.root).as_posix()
            if key.startswith("_originals"):
                continue
            if not key.startswith(Prefix):
                continue
            stat = path.stat()
            contents.append({"Key": key, "Size": stat.st_size, "LastModified": stat.st_mtime})
        # Two pages, so the pagination loop is actually exercised.
        midpoint = len(contents) // 2
        yield {"Contents": contents[:midpoint]}
        yield {"Contents": contents[midpoint:]}


class FakeS3Mover:
    """A directory-backed ``download``; records every call.

    ``drop`` makes it behave like ``S3Mover`` under a mistaken ``include``/``exclude``:
    it reports success while delivering nothing, which is the failure mode
    ``run_download_plan``'s post-condition exists to catch.
    """

    def __init__(self, root: Path, *, drop: tuple[str, ...] = (), truncate: tuple[str, ...] = ()) -> None:
        self.root = Path(root)
        self.calls: list[tuple[str, str]] = []
        self.drop = drop
        self.truncate = truncate

    def download(self, remote_path: str, local_path: str, logger: Any = None, **kwargs: Any) -> None:
        del logger, kwargs
        self.calls.append((remote_path, str(local_path)))
        key = remote_path.split("/", 3)[3]
        if any(fragment in key for fragment in self.drop):
            return
        destination = Path(local_path)
        destination.parent.mkdir(parents=True, exist_ok=True)
        if any(fragment in key for fragment in self.truncate):
            destination.write_bytes(b"")
            return
        shutil.copy2(self.root / key, destination)

    def list_keys(self, remote_prefix: Any, logger: Any = None) -> list[str]:
        """``S3Mover.list_keys``: every file in the directory-backed bucket under the prefix."""
        del logger
        return filter_keys(keys_under_root(self.root), remote_prefix)
