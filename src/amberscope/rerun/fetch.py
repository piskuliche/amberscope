"""Plan, execute and verify the download of a selected part of a backup tree.

Why this is a plan and not a prefix download
--------------------------------------------

``S3Mover.download`` on a prefix accepts ``include=`` / ``exclude=`` lists, and both
are the wrong tool here for two independent reasons
(``amberstudio/src/amberstudio/execution/s3mover.py:721-745``):

1. They are ``re.search`` **regexes**, not globs.  ``*.nc`` is not a pattern that
   matches trajectory names; it is a pattern that fails to compile the way a reader
   expects and silently matches nothing useful.
2. They **fail open**.  ``found_remote_objects`` is set *before* the filter runs, so
   a filter that excludes everything produces a successful download of zero files,
   indistinguishable from a successful download of everything.  ``include``
   additionally short-circuits ``exclude``.

So the flow here is index -> plan -> fetch -> **assert the post-condition**: every
object the plan named must exist on disk afterwards.  That check is the only thing
standing between a filter mistake and an analysis that runs happily on a fraction of
the data.

What a plan contains
--------------------

``S3Backup`` copies ``.nc`` / ``.dcd`` raw and wraps everything else in a
*single-file* ``.tar.zst`` (``arcname=file_path.name``, so the archive is flat).
:func:`extract_single` unwraps those, which is also what makes a remlog usable at
all: ``Remlog._check_file`` compares ``filepath.suffix``, and
``Path("remd_x.log.tar.zst").suffix`` is ``".zst"``.
"""

from __future__ import annotations

import logging
import shutil
import tarfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Iterator, Optional, Sequence

import zstandard as zstd

from .index import BackupIndex, BackupNode
from .keys import ROLE_BULK, ROLE_ENDPOINT, ROLE_RESTART

__all__ = (
    "ARCHIVE_SUFFIX",
    "DownloadPlan",
    "FetchItem",
    "IncompleteDownloadError",
    "build_download_plan",
    "extract_single",
    "extract_downloads",
    "roles_for",
    "run_download_plan",
)

logger = logging.getLogger(__name__)

#: The wrapper ``BaseS3Backup._stage_entries`` puts around every non-binary artifact.
ARCHIVE_SUFFIX = ".tar.zst"


class IncompleteDownloadError(RuntimeError):
    """A download finished "successfully" without producing every planned file.

    This is the K6 guard.  ``S3Mover`` reports success on an empty filtered
    download, so the absence of an exception says nothing; only comparing the plan
    against the filesystem does.
    """


@dataclass(frozen=True)
class FetchItem:
    """One object to download, and where it goes.

    Attributes
    ----------
    url : str
        Full ``s3://bucket/key`` URL, so ``S3Mover.download`` takes the
        single-object path rather than the prefix path.
    key : str
        The bare object key, used in error messages and post-condition reporting.
    local_path : Path
        Destination.  Always inside the trial directory this item belongs to.
    trial : int
        Trial number.
    leg : str
        Leg name (``binder_src`` is kept distinct from ``binder``).
    role : str
        See :data:`~amberscope.rerun.keys.ROLES`.
    size : int
        Reported object size, for costing a plan before running it.
    """

    url: str
    key: str
    local_path: Path
    trial: int
    leg: str
    role: str
    size: int = 0

    @property
    def is_archive(self) -> bool:
        """``True`` when this object is a single-file ``.tar.zst`` wrapper."""
        return self.local_path.name.endswith(ARCHIVE_SUFFIX)


@dataclass(frozen=True)
class DownloadPlan:
    """An explicit, inspectable list of objects to fetch.

    Attributes
    ----------
    items : tuple of FetchItem
        Sorted by local path, so a plan is deterministic and diffable.
    dest_root : Path
        The ``__trials__`` root every item lands under.
    """

    items: tuple[FetchItem, ...]
    dest_root: Path

    def __len__(self) -> int:
        return len(self.items)

    def __iter__(self) -> Iterator[FetchItem]:
        return iter(self.items)

    def __bool__(self) -> bool:
        return bool(self.items)

    @property
    def total_bytes(self) -> int:
        """Sum of :attr:`FetchItem.size` over :attr:`items`."""
        return sum(item.size for item in self.items)

    @property
    def trial_dirs(self) -> tuple[Path, ...]:
        """Every distinct trial directory this plan writes into, sorted."""
        return tuple(sorted({item.local_path.parent for item in self.items}))

    def for_trial(self, trial: int, leg: str) -> tuple[FetchItem, ...]:
        """Return the items belonging to one ``(trial, leg)``."""
        return tuple(item for item in self.items if item.trial == trial and item.leg == leg)

    def describe(self) -> str:
        """Return a short human-readable summary, for ``--dry-run`` and logs."""
        by_role: dict[str, int] = {}
        for item in self.items:
            by_role[item.role] = by_role.get(item.role, 0) + 1
        roles = ", ".join(f"{role}={count}" for role, count in sorted(by_role.items())) or "empty"
        return f"{len(self.items)} object(s), {self.total_bytes} byte(s) [{roles}] -> {self.dest_root}"


def roles_for(*, need_trajectories: bool = True, need_restarts: bool = False) -> tuple[str, ...]:
    """Return the node roles a plan should include.

    The bulk node is always included: it is the only source of the topology, the
    reference restart, the per-lambda ``.mdout`` set and the remlog.

    Parameters
    ----------
    need_trajectories : bool, default True
        Include :data:`~amberscope.rerun.keys.ROLE_ENDPOINT` nodes.  A
        replica-exchange-only run needs no ``.nc`` at all, and endpoint trajectories
        are by far the largest thing in a backup -- so this is the flag that makes a
        REM rerun cheap.
    need_restarts : bool, default False
        Include :data:`~amberscope.rerun.keys.ROLE_RESTART` nodes.  Off by default:
        the bulk node already carries a full per-lambda ``.rst7`` set whose
        basenames collide with the dedicated restart node's
        (``amberstudio/src/amberstudio/flows/rbfeproduction.py:415-431``), so
        fetching both into one trial directory would have one silently overwrite
        the other.

    Returns
    -------
    tuple of str

    Examples
    --------
    >>> roles_for()
    ('bulk', 'endpoint')
    >>> roles_for(need_trajectories=False)
    ('bulk',)
    """
    roles = [ROLE_BULK]
    if need_trajectories:
        roles.append(ROLE_ENDPOINT)
    if need_restarts:
        roles.append(ROLE_RESTART)
    return tuple(roles)


def build_download_plan(
    nodes: Sequence[BackupNode],
    *,
    index: BackupIndex,
    dest_root: Path,
) -> DownloadPlan:
    """Lay out one :class:`FetchItem` per object of every selected node.

    Objects from every node of the same ``(trial, leg)`` land in **one** directory,
    ``<dest_root>/t{trial}_{leg}/``.  That is deliberate: the bulk node and the
    endpoint node together are what a single ``LambdaMDRun`` work directory held, and
    ``ScopeRerunSource`` reads that directory as a unit.  It is also why
    :data:`~amberscope.rerun.keys.ROLE_RESTART` is excluded by default -- see
    :func:`roles_for`.

    Parameters
    ----------
    nodes : Sequence[BackupNode]
        Already filtered, e.g. by :meth:`~amberscope.rerun.index.BackupGroup.select`.
        Nodes with no parsed key are skipped.
    index : BackupIndex
        Used only to turn keys into ``s3://`` URLs.
    dest_root : Path
        The ``__trials__`` root.

    Returns
    -------
    DownloadPlan

    Raises
    ------
    ValueError
        If two selected objects would land on the same local path.  That means two
        node directories carried the same basename for one ``(trial, leg)`` -- the
        K7 collision -- and silently letting the second win is exactly the data loss
        this module exists to prevent.
    """
    items: list[FetchItem] = []
    claimed: dict[Path, str] = {}

    for node in nodes:
        key = node.key
        if key is None:
            continue
        trial_dir = Path(dest_root, key.trial_dirname)
        for obj in node.objects:
            local_path = trial_dir / obj.filename
            previous = claimed.get(local_path)
            if previous is not None:
                raise ValueError(
                    f"Backup objects '{previous}' and '{obj.key}' both stage to {local_path}. "
                    f"Two node directories carry the same basename for trial {key.trial} leg "
                    f"'{key.leg}'; narrow the selection (see amberscope.rerun.fetch.roles_for)."
                )
            claimed[local_path] = obj.key
            items.append(
                FetchItem(
                    url=index.url_for(obj.key),
                    key=obj.key,
                    local_path=local_path,
                    trial=key.trial,
                    leg=key.leg,
                    role=key.role,
                    size=obj.size,
                )
            )

    return DownloadPlan(items=tuple(sorted(items, key=lambda item: item.local_path)), dest_root=Path(dest_root))


def run_download_plan(
    plan: DownloadPlan,
    mover: Any,
    *,
    node_logger: Optional[logging.Logger] = None,
    dry_run: bool = False,
) -> tuple[Path, ...]:
    """Download every item of ``plan``, then verify that every item arrived.

    Each object is fetched by its **full key**, which sends ``S3Mover.download``
    down its single-file branch.  The prefix branch is avoided on purpose: that is
    where the fail-open ``include``/``exclude`` filtering lives.

    Parameters
    ----------
    plan : DownloadPlan
    mover : Any
        Anything with ``download(remote_path, local_path, logger=...)``.  amberscope
        injects a directory-backed fake in tests; nothing here imports boto3.
    node_logger : logging.Logger, optional
        Forwarded to the mover and used for progress messages.  Defaults to this
        module's logger, never to ``None`` -- a silent failure path is the bug this
        whole module is a reaction to.
    dry_run : bool, default False
        Log the plan and return without downloading or verifying.

    Returns
    -------
    tuple of Path
        The local paths, in plan order.

    Raises
    ------
    IncompleteDownloadError
        When any planned path is missing or empty afterwards.
    """
    active_logger = node_logger if node_logger is not None else logger
    active_logger.info("Backup download plan: %s", plan.describe())

    if dry_run:
        for item in plan:
            active_logger.info("[DRY RUN] %s -> %s", item.url, item.local_path)
        return tuple(item.local_path for item in plan)

    for directory in plan.trial_dirs:
        directory.mkdir(parents=True, exist_ok=True)

    for item in plan:
        mover.download(item.url, str(item.local_path), logger=active_logger)

    missing = [item for item in plan if not item.local_path.is_file()]
    empty = [item for item in plan if item.local_path.is_file() and item.local_path.stat().st_size == 0]
    if missing or empty:
        details = "\n".join(
            f"  - {kind}: {item.key} -> {item.local_path}"
            for kind, group in (("missing", missing), ("empty", empty))
            for item in group
        )
        raise IncompleteDownloadError(
            f"{len(missing)} planned object(s) missing and {len(empty)} empty after downloading "
            f"{len(plan)} object(s) from the backup:\n{details}\n"
            "S3Mover reports success on a filtered download that transferred nothing "
            "(its include/exclude are re.search regexes applied after the 'any objects found' "
            "check), so this post-condition is the only thing that catches it."
        )

    return tuple(item.local_path for item in plan)


def extract_single(archive: Path, dest_dir: Optional[Path] = None, *, remove_archive: bool = True) -> Path:
    """Unwrap a single-file ``.tar.zst`` produced by ``BaseS3Backup._write_zstd``.

    The archive is flat by construction (``tar.add(file_path, arcname=file_path.name)``)
    and holds exactly one regular file.  Anything else is rejected rather than
    tolerated: a multi-member archive here means the layout changed, and picking
    "the first member" would quietly analyse the wrong file.

    Parameters
    ----------
    archive : Path
        The ``*.tar.zst`` file.
    dest_dir : Path, optional
        Where to write the member.  Defaults to the archive's own directory.
    remove_archive : bool, default True
        Delete the wrapper once extraction succeeds, so the staged tree contains
        only files an artifact class can actually open.

    Returns
    -------
    Path
        The extracted file.

    Raises
    ------
    ValueError
        If ``archive`` is not a ``.tar.zst``, holds anything other than exactly one
        regular file, or names a member with a path separator (a tar-traversal
        attempt, and impossible for anything this code wrote).
    """
    archive = Path(archive)
    if not archive.name.endswith(ARCHIVE_SUFFIX):
        raise ValueError(f"Not a single-file backup archive: {archive}")
    target_dir = Path(dest_dir) if dest_dir is not None else archive.parent
    target_dir.mkdir(parents=True, exist_ok=True)

    dctx = zstd.ZstdDecompressor()
    with open(archive, "rb") as raw:
        with dctx.stream_reader(raw) as decompressed:
            with tarfile.open(fileobj=decompressed, mode="r|") as tar:
                members = []
                for member in tar:
                    if not member.isfile():
                        continue
                    name = member.name
                    if "/" in name or "\\" in name or Path(name).is_absolute() or name in ("", ".", ".."):
                        raise ValueError(f"Refusing to extract member {name!r} from {archive}: not a bare filename.")
                    members.append(name)
                    if len(members) > 1:
                        raise ValueError(
                            f"Expected exactly one file in {archive}, found at least {len(members)}: {members}. "
                            "S3Backup writes single-file wrappers; a multi-member archive means the "
                            "backup layout changed."
                        )
                    # Written by hand rather than via `TarFile.extract`, whose
                    # `filter=` argument does not exist on Python 3.10 and whose
                    # default changes in 3.14. The member name is already validated
                    # above, so there is nothing left for a filter to do.
                    source = tar.extractfile(member)
                    if source is None:  # pragma: no cover - `isfile()` was already checked
                        raise ValueError(f"Member {name!r} of {archive} is not readable.")
                    with source, open(target_dir / name, "wb") as handle:
                        shutil.copyfileobj(source, handle)

    if not members:
        raise ValueError(f"Expected exactly one file in {archive}, found none.")

    extracted = target_dir / members[0]
    if remove_archive:
        archive.unlink()
    return extracted


def extract_downloads(paths: Iterable[Path], *, node_logger: Optional[logging.Logger] = None) -> tuple[Path, ...]:
    """Unwrap every ``.tar.zst`` in ``paths`` and pass everything else through.

    Parameters
    ----------
    paths : Iterable[Path]
        Freshly downloaded files.
    node_logger : logging.Logger, optional

    Returns
    -------
    tuple of Path
        The materialized files, in input order, with archives replaced by their
        single member.
    """
    active_logger = node_logger if node_logger is not None else logger
    materialized: list[Path] = []
    for path in paths:
        path = Path(path)
        if path.name.endswith(ARCHIVE_SUFFIX):
            extracted = extract_single(path)
            active_logger.debug("Extracted %s -> %s", path.name, extracted.name)
            materialized.append(extracted)
        else:
            materialized.append(path)
    return tuple(materialized)
