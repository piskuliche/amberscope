"""Turn a flat S3 object listing into a navigable model of a backup tree.

The index is deliberately built from a *listing*, never from a prefix download.
``S3Mover``'s ``include``/``exclude`` are ``re.search`` regexes (not globs) applied
after ``found_remote_objects`` has already been set, so they **fail open**: an
expression that matches nothing yields a successful, empty download rather than an
error (``amberstudio/src/amberstudio/execution/s3mover.py:721-745``).  Listing first
and planning explicitly is what lets :mod:`amberscope.rerun.fetch` assert a real
post-condition afterwards.

The only structure this module adds on top of :mod:`amberscope.rerun.keys` is
grouping, flow-name resolution, and selection.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Iterable, Iterator, Mapping, Optional, Sequence

from .keys import (
    NodeKey,
    RunGroup,
    is_ignored_node_id,
    parse_node_dir,
    parse_run_group,
    recover_flow_name,
    unknown_layout_error,
)

__all__ = (
    "BackupGroup",
    "BackupIndex",
    "BackupNode",
    "BackupObject",
    "FLOW_NAME_FROM_NODE_ID",
    "FLOW_NAME_FROM_OVERRIDE",
    "FLOW_NAME_FROM_SCRIPT",
    "FLOW_NAME_PLACEHOLDER",
    "FlowName",
    "PLACEHOLDER_FLOW_NAME",
    "build_index",
    "index_backup_url",
    "list_backup_objects",
    "summarize",
)

logger = logging.getLogger(__name__)

#: Where a resolved flow name came from.  Recorded rather than inferred, because the
#: reconstructed MD node id -- and therefore every analysis work node id and every
#: uploaded S3 key -- is built from it.
FLOW_NAME_FROM_NODE_ID = "node_id"
FLOW_NAME_FROM_SCRIPT = "script_object"
FLOW_NAME_FROM_OVERRIDE = "override"
FLOW_NAME_PLACEHOLDER = "placeholder"

#: Used when nothing in the backup names the flow and the caller passed no override.
#: Deliberately obvious in a node id, because that is where it will surface.
PLACEHOLDER_FLOW_NAME = "unknownflow"


@dataclass(frozen=True)
class FlowName:
    """A resolved producing-flow name plus how it was resolved.

    Attributes
    ----------
    name : str
        The flow name used to rebuild MD node ids.
    source : str
        One of :data:`FLOW_NAME_FROM_NODE_ID`, :data:`FLOW_NAME_FROM_SCRIPT`,
        :data:`FLOW_NAME_FROM_OVERRIDE`, :data:`FLOW_NAME_PLACEHOLDER`.
    """

    name: str
    source: str

    @property
    def is_placeholder(self) -> bool:
        """``True`` when the name was invented rather than recovered."""
        return self.source == FLOW_NAME_PLACEHOLDER


@dataclass(frozen=True)
class BackupObject:
    """One object in the backup tree.

    Attributes
    ----------
    key : str
        Full S3 key, without the ``s3://bucket/`` scheme.
    size : int
        Object size in bytes.  Carried so a plan can be costed before it runs.
    last_modified : datetime or None
        As reported by ``list_objects_v2``; ``None`` when the source did not
        provide one.
    """

    key: str
    size: int = 0
    last_modified: Optional[datetime] = None

    @property
    def filename(self) -> str:
        """The basename of :attr:`key`."""
        return self.key.rsplit("/", 1)[-1]


@dataclass(frozen=True)
class BackupNode:
    """One ``<node_id>-<sysname>-<hash>-<date>`` directory and its objects.

    Attributes
    ----------
    node_id : str
        Node id with the run-group suffix stripped.
    dir_name : str
        The directory name as it appears in S3.
    key : NodeKey or None
        ``None`` only on the ``strict_layout=False`` path, for a directory that
        matched neither convention.
    objects : tuple of BackupObject
        Every object directly beneath this directory, sorted by key.
    """

    node_id: str
    dir_name: str
    key: Optional[NodeKey]
    objects: tuple[BackupObject, ...] = ()

    @property
    def total_bytes(self) -> int:
        """Sum of :attr:`BackupObject.size` over :attr:`objects`."""
        return sum(obj.size for obj in self.objects)


@dataclass
class BackupGroup:
    """One ``<sysname>-<hash>-<date>`` run group.

    Attributes
    ----------
    group : RunGroup
        The parsed group identity.  Pinned verbatim onto the analysis upload, so
        that a reader can join the results back to the backup they came from.
    nodes : list of BackupNode
        Every node directory found, parsed or not.
    scripts : list of BackupObject
        The bare captured-script objects sitting directly under the group prefix.
    ignored : list of str
        Node ids skipped by design (``s3backup_*`` / ``s3results_*``).
    """

    group: RunGroup
    nodes: list[BackupNode] = field(default_factory=list)
    scripts: list[BackupObject] = field(default_factory=list)
    ignored: list[str] = field(default_factory=list)

    @property
    def name(self) -> str:
        """``<sysname>-<hash>-<date>``."""
        return self.group.name

    @property
    def sysname(self) -> str:
        """The original system name."""
        return self.group.sysname

    @property
    def parsed_nodes(self) -> list[BackupNode]:
        """Only the nodes whose directory name parsed into a :class:`NodeKey`."""
        return [node for node in self.nodes if node.key is not None]

    @property
    def trials(self) -> list[tuple[int, str]]:
        """Sorted, de-duplicated ``(trial, leg)`` pairs present in this group."""
        seen = {node.key.trial_key for node in self.parsed_nodes if node.key is not None}
        return sorted(seen)

    def resolve_flow_name(self, override: Optional[str] = None) -> FlowName:
        """Resolve the producing flow's name, recording where it came from.

        Order of preference:

        1. ``override`` -- the ``--flow-name`` escape hatch.
        2. A convention-A node id, which carries the flow name inline.
        3. The bare captured-script object (:func:`~amberscope.rerun.keys.recover_flow_name`).
        4. :data:`PLACEHOLDER_FLOW_NAME`, with a loud warning.

        The override wins over the in-band sources on purpose: a caller who passes
        it has looked at the tree, and a wrong-but-present in-band name would
        otherwise be unfixable.

        Parameters
        ----------
        override : str, optional
            Caller-supplied flow name.

        Returns
        -------
        FlowName
        """
        if override:
            return FlowName(override, FLOW_NAME_FROM_OVERRIDE)

        for node in self.parsed_nodes:
            if node.key is not None and node.key.flow_name:
                return FlowName(node.key.flow_name, FLOW_NAME_FROM_NODE_ID)

        for script in self.scripts:
            recovered = recover_flow_name(script.filename, self.group)
            if recovered:
                return FlowName(recovered, FLOW_NAME_FROM_SCRIPT)

        logger.warning(
            "Could not recover the producing flow name for run group '%s': no convention-A node id "
            "and no usable captured-script object (%d script object(s) seen). Falling back to the "
            "placeholder %r, which will appear verbatim in every reconstructed work node id, report "
            "filename and uploaded S3 key. Pass an explicit flow name to avoid this.",
            self.name,
            len(self.scripts),
            PLACEHOLDER_FLOW_NAME,
        )
        return FlowName(PLACEHOLDER_FLOW_NAME, FLOW_NAME_PLACEHOLDER)

    def select(
        self,
        *,
        trials: Optional[Iterable[int]] = None,
        legs: Optional[Iterable[str]] = None,
        roles: Optional[Iterable[str]] = None,
    ) -> list[BackupNode]:
        """Filter :attr:`parsed_nodes` by trial, leg and role.

        Every filter is ``None`` by default, meaning "no restriction".  An empty
        (but not ``None``) collection means "nothing matches", which is the honest
        reading and keeps ``roles=()`` from silently behaving like ``roles=None``.

        Parameters
        ----------
        trials : Iterable[int], optional
            Trial numbers to keep.
        legs : Iterable[str], optional
            Leg names to keep, matched against :attr:`NodeKey.leg` verbatim
            (so ``binder`` does **not** select ``binder_src``).
        roles : Iterable[str], optional
            Roles to keep; see :data:`~amberscope.rerun.keys.ROLES`.

        Returns
        -------
        list of BackupNode
            Sorted by ``(trial, leg, role)`` for determinism.
        """
        wanted_trials = None if trials is None else set(trials)
        wanted_legs = None if legs is None else set(legs)
        wanted_roles = None if roles is None else set(roles)

        selected: list[BackupNode] = []
        for node in self.parsed_nodes:
            key = node.key
            assert key is not None  # narrowed by `parsed_nodes`
            if wanted_trials is not None and key.trial not in wanted_trials:
                continue
            if wanted_legs is not None and key.leg not in wanted_legs:
                continue
            if wanted_roles is not None and key.role not in wanted_roles:
                continue
            selected.append(node)
        return sorted(selected, key=lambda n: (n.key.trial, n.key.leg, n.key.role))  # type: ignore[union-attr]


@dataclass
class BackupIndex:
    """Every run group found under one listing prefix.

    Attributes
    ----------
    bucket : str
        Source bucket.
    prefix : str
        Listing prefix, without leading or trailing slashes.
    groups : dict[str, BackupGroup]
        Keyed by ``<sysname>-<hash>-<date>``, insertion-ordered by group name.
    unmatched : list[str]
        Keys that sat under ``prefix`` but did not fit the backup layout at all
        (fewer than two path components, or an unparsable group directory).
    """

    bucket: str
    prefix: str
    groups: dict[str, BackupGroup] = field(default_factory=dict)
    unmatched: list[str] = field(default_factory=list)

    def __len__(self) -> int:
        return len(self.groups)

    def __iter__(self) -> Iterator[BackupGroup]:
        return iter(self.groups.values())

    def __bool__(self) -> bool:
        return bool(self.groups)

    def url_for(self, key: str) -> str:
        """Return the full ``s3://`` URL for an object key in this index."""
        return f"s3://{self.bucket}/{key}"

    def group_for(self, name: str) -> BackupGroup:
        """Return one group by name, or raise ``KeyError`` naming what is available."""
        try:
            return self.groups[name]
        except KeyError as exc:
            available = ", ".join(sorted(self.groups)) or "<none>"
            raise KeyError(
                f"No run group '{name}' under s3://{self.bucket}/{self.prefix}. Available: {available}"
            ) from exc

    def only_group(self) -> BackupGroup:
        """Return the single group, raising when the listing holds zero or many.

        Raises
        ------
        FileNotFoundError
            When the listing produced no run group at all.
        ValueError
            When more than one group is present; the caller must choose.
        """
        if not self.groups:
            raise FileNotFoundError(
                f"No backup run groups found under s3://{self.bucket}/{self.prefix}. "
                f"Expected at least one '<sysname>-<hash>-<date>/' directory."
            )
        if len(self.groups) > 1:
            available = ", ".join(sorted(self.groups))
            raise ValueError(
                f"s3://{self.bucket}/{self.prefix} holds {len(self.groups)} run groups; "
                f"select one explicitly. Available: {available}"
            )
        return next(iter(self.groups.values()))


def list_backup_objects(s3_client: Any, bucket: str, prefix: str) -> list[BackupObject]:
    """Page through ``list_objects_v2`` and return every object under ``prefix``.

    Directory markers (keys ending in ``/``) are dropped, matching what
    ``S3Mover._download_directory`` does.

    Parameters
    ----------
    s3_client : Any
        A boto3 S3 client, or anything exposing a compatible
        ``get_paginator("list_objects_v2")``.  amberscope's test suite injects a
        fake here; nothing in this module imports boto3.
    bucket : str
        Bucket name.
    prefix : str
        Key prefix.

    Returns
    -------
    list of BackupObject
        Sorted by key.
    """
    paginator = s3_client.get_paginator("list_objects_v2")
    objects: list[BackupObject] = []
    for page in paginator.paginate(Bucket=bucket, Prefix=prefix):
        for entry in page.get("Contents", ()):
            key = entry["Key"]
            if key.endswith("/"):
                continue
            objects.append(
                BackupObject(
                    key=key,
                    size=int(entry.get("Size", 0)),
                    last_modified=entry.get("LastModified"),
                )
            )
    return sorted(objects, key=lambda obj: obj.key)


def build_index(
    objects: Iterable[BackupObject],
    *,
    bucket: str,
    prefix: str,
    strict_layout: bool = True,
) -> BackupIndex:
    """Group a flat object listing into run groups and node directories.

    Parameters
    ----------
    objects : Iterable[BackupObject]
        As returned by :func:`list_backup_objects`.
    bucket : str
        Bucket the objects came from.
    prefix : str
        The listing prefix; stripped off each key before parsing.
    strict_layout : bool, default True
        When ``True``, a node directory matching neither convention raises
        :class:`~amberscope.rerun.keys.UnknownBackupLayoutError`.  When ``False``,
        each one is logged at WARNING and kept on the index with ``key=None`` --
        visible, but not selectable, since :meth:`BackupGroup.select` only ever
        returns parsed nodes.

    Returns
    -------
    BackupIndex

    Raises
    ------
    UnknownBackupLayoutError
        See ``strict_layout``.
    """
    normalized_prefix = prefix.strip("/")
    index = BackupIndex(bucket=bucket, prefix=normalized_prefix)

    # Two passes' worth of accumulation in one loop: group -> dir_name -> objects.
    group_objects: dict[str, dict[str, list[BackupObject]]] = {}
    group_scripts: dict[str, list[BackupObject]] = {}
    parsed_groups: dict[str, RunGroup] = {}

    for obj in objects:
        relative = obj.key
        if normalized_prefix:
            if not relative.startswith(normalized_prefix):
                index.unmatched.append(obj.key)
                continue
            relative = relative[len(normalized_prefix) :]
        relative = relative.lstrip("/")
        parts = relative.split("/")
        if len(parts) < 2:
            index.unmatched.append(obj.key)
            continue

        group_name = parts[0]
        run_group = parsed_groups.get(group_name)
        if run_group is None:
            run_group = parse_run_group(group_name)
            if run_group is None:
                index.unmatched.append(obj.key)
                continue
            parsed_groups[group_name] = run_group
            group_objects.setdefault(group_name, {})
            group_scripts.setdefault(group_name, [])

        if len(parts) == 2:
            # A bare object directly under the group prefix: the captured script.
            group_scripts[group_name].append(obj)
            continue

        group_objects[group_name].setdefault(parts[1], []).append(obj)

    for group_name in sorted(parsed_groups):
        run_group = parsed_groups[group_name]
        backup_group = BackupGroup(group=run_group, scripts=sorted(group_scripts[group_name], key=lambda o: o.key))
        unknown: list[str] = []

        for dir_name in sorted(group_objects[group_name]):
            node_id = dir_name
            stripped = dir_name[: -len(run_group.suffix)] if dir_name.endswith(run_group.suffix) else None
            if stripped:
                node_id = stripped
            if is_ignored_node_id(node_id):
                backup_group.ignored.append(node_id)
                continue
            node_key = parse_node_dir(dir_name, run_group)
            if node_key is None:
                unknown.append(dir_name)
            backup_group.nodes.append(
                BackupNode(
                    node_id=node_id,
                    dir_name=dir_name,
                    key=node_key,
                    objects=tuple(sorted(group_objects[group_name][dir_name], key=lambda o: o.key)),
                )
            )

        if unknown:
            if strict_layout:
                raise unknown_layout_error(unknown, group_name=group_name)
            for dir_name in unknown:
                logger.warning(
                    "Backup node directory '%s' under run group '%s' matches neither node-id "
                    "convention; its contents will not be re-analyzed.",
                    dir_name,
                    group_name,
                )

        index.groups[group_name] = backup_group

    return index


def index_backup_url(
    s3_client: Any,
    url: str,
    *,
    strict_layout: bool = True,
) -> BackupIndex:
    """List and index one ``s3://bucket/prefix`` backup location.

    Parameters
    ----------
    s3_client : Any
        See :func:`list_backup_objects`.
    url : str
        ``s3://bucket/prefix``.
    strict_layout : bool, default True
        Forwarded to :func:`build_index`.

    Returns
    -------
    BackupIndex

    Raises
    ------
    FileNotFoundError
        When the listing is entirely empty -- distinguished from "listed fine but
        held no recognizable run group", which surfaces from
        :meth:`BackupIndex.only_group`.
    """
    from amberstudio.execution import S3URL  # local import: boto3 is an optional extra

    parsed = S3URL.parse(url)
    objects = list_backup_objects(s3_client, parsed.bucket, parsed.key)
    if not objects:
        raise FileNotFoundError(f"No objects found at {url}.")
    return build_index(objects, bucket=parsed.bucket, prefix=parsed.key, strict_layout=strict_layout)


def summarize(index: BackupIndex) -> Mapping[str, Sequence[str]]:
    """Return a small, printable summary of what an index holds.

    Parameters
    ----------
    index : BackupIndex

    Returns
    -------
    Mapping[str, Sequence[str]]
        ``{group_name: ["t0_complex (bulk, endpoint)", ...]}``, sorted throughout.
    """
    summary: dict[str, list[str]] = {}
    for group in index:
        roles_by_trial: dict[tuple[int, str], list[str]] = {}
        for node in group.parsed_nodes:
            assert node.key is not None
            roles_by_trial.setdefault(node.key.trial_key, []).append(node.key.role)
        summary[group.name] = [
            f"t{trial}_{leg} ({', '.join(sorted(set(roles)))})"
            for (trial, leg), roles in sorted(roles_by_trial.items())
        ]
    return summary
