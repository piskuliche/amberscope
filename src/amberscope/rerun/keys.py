"""The S3 key grammar ``S3Backup`` writes, parsed back.

Everything in :mod:`amberscope.rerun` is built on this module, so it is deliberately
pure: no network, no filesystem, no logging side effects beyond the warnings the
non-strict layout path emits.

The layout, as of ``b3f1506`` ("S3Backup: don't tar files", 2026-06-30)::

    s3://bucket/<prefix>/<sysname>-<hash>-<date>/
        <node_id>-<sysname>-<hash>-<date>/
            complex_<sys>_0.00000.nc          # .nc/.dcd copied RAW
            remd_<sys>.log.tar.zst            # everything else -> single-file .tar.zst
        <script-stem>-s3backup_<flowname>-<sysname>-<hash>-<date>.py   # bare object

Two things make this harder than it looks.

1. **The date contains dashes.**  So the *run group* directory is parsed first --
   it is unambiguous, because the tail is anchored -- and the resulting
   ``-<sysname>-<hash>-<date>`` suffix is then stripped off each node directory.
   ``sysname`` may itself contain ``-`` (RBFE/CBFE edges use ``~``, but nothing
   forbids a dash), which is why the sysname group is greedy ``.+`` and the hash
   is ``[^-]+`` rather than ``[0-9a-f]{8}``:
   ``BaseS3Backup.__init__`` accepts a caller-supplied ``unique_hash``, so the
   8-hex-character shape is a default, not a guarantee.

2. **The seven producer flows use two different node-id conventions.**  See
   :data:`CONVENTION_B_RE` and :data:`CONVENTION_A_RE`.  In convention A the leg
   must be *enumerated*, never ``\\w+``: ``endpoint_binder_srcfilter_t0_cbfe`` is
   a real node id (``amberstudio/src/amberstudio/flows/cbfeproduction.py:517``) --
   there is no underscore before ``filter``, so a greedy word class swallows the
   ``filter`` token and mis-parses the leg.

Unrecognized node directories are **never silent**.  Callers that pass
``strict_layout=True`` (the default everywhere) get an
:class:`UnknownBackupLayoutError` naming the offenders *and* restating both
conventions; ``strict_layout=False`` downgrades that to one warning each.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Iterable, Optional, Sequence

from amberscope.injection.legs import ENV_BY_LEG

__all__ = (
    "CONVENTION_A",
    "CONVENTION_A_RE",
    "CONVENTION_B",
    "CONVENTION_B_RE",
    "CONVENTIONS_HELP",
    "IGNORED_NODE_PREFIXES",
    "LEGS",
    "NodeKey",
    "ROLES",
    "ROLE_BULK",
    "ROLE_ENDPOINT",
    "ROLE_RESTART",
    "RUN_GROUP_RE",
    "RunGroup",
    "UnknownBackupLayoutError",
    "env_for_leg",
    "is_ignored_node_id",
    "looks_like_backup_tree",
    "md_node_id",
    "parse_node_dir",
    "parse_node_id",
    "parse_run_group",
    "recover_flow_name",
    "strip_group_suffix",
)


class UnknownBackupLayoutError(ValueError):
    """A node directory in the backup tree matches neither node-id convention.

    Raised only on the ``strict_layout=True`` path.  The message names every
    offending directory and restates both conventions, because the realistic
    cause is an eighth producer flow whose backup node ids were never added here
    -- and silently dropping its trials would produce an analysis that *looks*
    complete.
    """


#: The run-group directory: ``<sysname>-<hash>-<date>``.  ``sysname`` is greedy so a
#: dash inside it is absorbed; the hash is "anything without a dash" because
#: ``BaseS3Backup`` accepts a caller-supplied ``unique_hash``.
RUN_GROUP_RE = re.compile(r"^(?P<sysname>.+)-(?P<hash>[^-]+)-(?P<date>\d{4}-\d{2}-\d{2})$")

#: Every leg name the seven production flows use.  ``binder_src`` / ``binder_dst`` come
#: from ``FlowCBFEProduction``'s two solvated-binder legs.
LEGS: tuple[str, ...] = ("complex", "binder", "binder_src", "binder_dst")

#: Longest first, so ``binder_src`` is preferred over ``binder`` on first try.  The
#: regex engine would backtrack into the right answer anyway; this just makes the
#: intent explicit and the match cheaper.
_LEG_ALT = "|".join(sorted(LEGS, key=len, reverse=True))

#: The "out" filter: everything the trial produced *except* the per-lambda
#: trajectories -- per-lambda ``.rst7`` and ``.mdout``, ``.mdin``, ``lambda.sch``,
#: the groupfile, the remlog, the topology, the reference restart, NMR restraints.
ROLE_BULK = "bulk"

#: ``FilterStates(endpoints=True)``: the endpoint-lambda ``.nc`` trajectories, and
#: nothing else.  Non-endpoint windows are never backed up.
ROLE_ENDPOINT = "endpoint"

#: A dedicated per-lambda ``.rst7`` node (``equil2`` / ``shifted`` / the convention-A
#: ``rst7_backup``).  Its basenames collide with the bulk node's own ``.rst7`` set
#: (``rbfeproduction.py:415-431``), so it is not staged by default.
ROLE_RESTART = "restart"

ROLES: tuple[str, ...] = (ROLE_BULK, ROLE_ENDPOINT, ROLE_RESTART)

#: ``t{trial}_{leg}[_{role}]`` -- ``abfeproduction``, ``rbfeproduction``,
#: ``abfeoptproduction``, ``rbfeoptproduction``.  No flow name in the node id.
CONVENTION_B = "B"
CONVENTION_B_RE = re.compile(r"^t(?P<trial>\d+)_(?P<leg>complex|binder)(?:_(?P<role>equil2_rst7|shifted_rst7|trajs))?$")

#: ``abfernaion`` (complex only), ``cbfeproduction`` (which adds ``binder_src`` /
#: ``binder_dst``) and ``cbfeoptproduction`` (which additionally backs up the shifted
#: restarts its ``LambdaAnhilationShift`` produces).  The flow name is present in the node
#: id, which is what makes the MD node id reconstructible without reading the captured
#: script.
#:
#: The ``_shifted_rst7_backup`` alternative must come **before** the plain
#: ``_rst7_backup`` one: the leg alternation is not anchored on its right, so
#: ``filter_binder_src_shifted_rst7_backup_t1_x`` would otherwise have to be rejected by
#: backtracking rather than matched by the more specific branch.  Both map to
#: :data:`ROLE_RESTART`; two restart nodes per ``(trial, leg)`` is already the norm --
#: convention B does the same for ``equil2_rst7`` / ``shifted_rst7`` -- and
#: :class:`NodeKey` retains the full ``node_id``, so they do not collide.
CONVENTION_A = "A"
CONVENTION_A_RE = re.compile(
    r"^(?:"
    rf"filterout_(?P<leg_bulk>{_LEG_ALT})_trajs_backup"
    rf"|filter_(?P<leg_shifted>{_LEG_ALT})_shifted_rst7_backup"
    rf"|filter_(?P<leg_rst7>{_LEG_ALT})_rst7_backup"
    rf"|endpoint_(?P<leg_endpoint>{_LEG_ALT})filter"
    r")_t(?P<trial>\d+)_(?P<flow>.+)$"
)

#: Node-id prefixes that legitimately appear in a backup tree and carry no trial:
#: the uploader's own captured-script entry and the results uploader.
IGNORED_NODE_PREFIXES: tuple[str, ...] = ("s3backup_", "s3results_")

#: Restated verbatim in :class:`UnknownBackupLayoutError`, because the person reading
#: that traceback is the person who has to decide which convention their flow follows.
CONVENTIONS_HELP = (
    "Recognized backup node-id conventions:\n"
    "  B (abfeproduction, rbfeproduction, abfeoptproduction, rbfeoptproduction):\n"
    f"    {CONVENTION_B_RE.pattern}\n"
    "  A (abfernaion, cbfeproduction, cbfeoptproduction):\n"
    f"    {CONVENTION_A_RE.pattern}\n"
    f"  Ignored, by design: node ids starting with {IGNORED_NODE_PREFIXES}."
)

#: Convention-A node-id shape -> role.
_A_ROLE_BY_GROUP = {
    "leg_bulk": ROLE_BULK,
    "leg_shifted": ROLE_RESTART,
    "leg_rst7": ROLE_RESTART,
    "leg_endpoint": ROLE_ENDPOINT,
}

#: Convention-B trailing token -> role.  ``None`` (no trailing token) is the bulk node.
_B_ROLE_BY_TOKEN = {
    None: ROLE_BULK,
    "trajs": ROLE_ENDPOINT,
    "equil2_rst7": ROLE_RESTART,
    "shifted_rst7": ROLE_RESTART,
}

#: How the backup's leg name maps onto an injection environment.
#:
#: ``binder_src`` / ``binder_dst`` collapse to ``binder`` deliberately.
#: ``amberscope.injection.selectors.ENV_CAPABILITIES`` has no entry for them, and an
#: environment absent from that mapping means *no gating at all* -- which would build
#: ``_protein_rmsd`` on a ligand-in-water box and fail with
#: ``Protein selection matched 0 atoms``.
#:
#: Defined in :mod:`amberscope.injection.legs` and aliased here.  The live injector
#: needs the same mapping and ``injection/*`` must never import from ``rerun/``, so
#: the definition sits on the injection side and this module re-exports it -- one
#: definition, two consumers, unchanged public name.
_ENV_BY_LEG = ENV_BY_LEG

#: How ``BaseS3Backup`` names the captured script object once the group suffix is off:
#: ``<script-stem>-s3backup_<flowname>``.  Every production flow names its backup node
#: ``f"s3backup_{self.name}"``.
_SCRIPT_NODE_MARKER = "-s3backup_"

#: The structural fingerprint of a post-``b3f1506`` tree, used by the deprecated legacy
#: runners to refuse a modern backup instead of silently returning nothing.
_GROUP_SHAPED_RE = re.compile(r"^.+-[^-]+-\d{4}-\d{2}-\d{2}$")


@dataclass(frozen=True)
class RunGroup:
    """One ``<sysname>-<hash>-<date>`` run-group directory.

    Attributes
    ----------
    sysname : str
        The original system name.  Reproduced verbatim on the analysis upload, so
        it is part of the reader-visible contract, not cosmetics.
    unique_hash : str
        Kept as a **string**.  ``BaseS3Backup.unique_hash`` is annotated
        ``Optional[int]`` but is always formatted into an f-string, and the value it
        generates is ``uuid4().hex[:8]``.  The annotation is wrong at the source; do
        not "fix" it, and do not coerce here.
    date_str : str
        ``YYYY-MM-DD``, as written by ``BaseS3Backup._current_date_str``.

    Examples
    --------
    >>> group = parse_run_group("jmc28-a1b2c3d4-2026-06-30")
    >>> group.sysname, group.unique_hash, group.date_str
    ('jmc28', 'a1b2c3d4', '2026-06-30')
    >>> group.name
    'jmc28-a1b2c3d4-2026-06-30'

    A dash inside the system name is absorbed by the greedy ``sysname`` group:

    >>> parse_run_group("my-sys-2-a1b2c3d4-2026-06-30").sysname
    'my-sys-2'
    """

    sysname: str
    unique_hash: str
    date_str: str

    @property
    def name(self) -> str:
        """The directory name this group was parsed from."""
        return f"{self.sysname}-{self.unique_hash}-{self.date_str}"

    @property
    def suffix(self) -> str:
        """The ``-<sysname>-<hash>-<date>`` tail every node directory carries."""
        return f"-{self.name}"


@dataclass(frozen=True)
class NodeKey:
    """A parsed backup node directory: which trial, which leg, which role.

    Attributes
    ----------
    node_id : str
        The original work node id, with the run-group suffix already stripped.
    trial : int
        Trial number, as it appears in the MD node id.
    leg : str
        One of :data:`LEGS`.
    role : str
        One of :data:`ROLES`.
    convention : str
        :data:`CONVENTION_A` or :data:`CONVENTION_B`.
    flow_name : str or None
        Present only for convention A, which carries it in the node id.  Convention
        B needs :func:`recover_flow_name` against the captured script object.

    Examples
    --------
    >>> key = parse_node_id("t1_complex_trajs")
    >>> key.trial, key.leg, key.role, key.convention, key.flow_name
    (1, 'complex', 'endpoint', 'B', None)

    The trap this module exists for -- no underscore before ``filter``:

    >>> key = parse_node_id("endpoint_binder_srcfilter_t2_cbfe")
    >>> key.trial, key.leg, key.role, key.flow_name
    (2, 'binder_src', 'endpoint', 'cbfe')
    >>> key.env
    'binder'
    """

    node_id: str
    trial: int
    leg: str
    role: str
    convention: str
    flow_name: Optional[str] = None

    @property
    def env(self) -> str:
        """The injection environment for this leg.  See :data:`_ENV_BY_LEG`."""
        return env_for_leg(self.leg)

    @property
    def trial_key(self) -> tuple[int, str]:
        """``(trial, leg)`` -- the identity a staged trial directory is named for."""
        return (self.trial, self.leg)

    @property
    def trial_dirname(self) -> str:
        """``t{trial}_{leg}`` -- the ``__trials__`` subdirectory name."""
        return f"t{self.trial}_{self.leg}"


def env_for_leg(leg: str) -> str:
    """Map a backup leg name onto an injection environment.

    Parameters
    ----------
    leg : str
        One of :data:`LEGS`.

    Returns
    -------
    str
        ``"complex"`` or ``"binder"``.  ``binder_src`` and ``binder_dst`` collapse
        to ``binder`` -- see :data:`_ENV_BY_LEG` for why that matters.

    Raises
    ------
    KeyError
        If ``leg`` is not a known leg.

    Examples
    --------
    >>> env_for_leg("binder_dst")
    'binder'
    """
    return _ENV_BY_LEG[leg]


def md_node_id(trial: int, leg: str, flow_name: str) -> str:
    """Reconstruct the production MD node id a live run would have used.

    All six production flows name their production ``LambdaMDRun``
    ``f"t{trial}_{node_system_label}_{name}"``, and ``inject_analysis`` builds every
    analysis work node id as ``f"{wnid_prefix}_{factory}_{target_node.node.id}"``.
    So this id -- not anything invented here -- is what makes a rerun's S3 key set
    equal to a live run's.

    Parameters
    ----------
    trial : int
        Trial number.
    leg : str
        One of :data:`LEGS`; ``binder_src`` / ``binder_dst`` are kept verbatim,
        because that is what ``node_system_label`` was.
    flow_name : str
        The producing flow's ``name``.

    Returns
    -------
    str

    Examples
    --------
    >>> md_node_id(1, "complex", "abfeproduction")
    't1_complex_abfeproduction'
    >>> md_node_id(0, "binder_src", "cbfe")
    't0_binder_src_cbfe'
    """
    return f"t{trial}_{leg}_{flow_name}"


def parse_run_group(name: str) -> Optional[RunGroup]:
    """Parse a ``<sysname>-<hash>-<date>`` run-group directory name.

    Parameters
    ----------
    name : str
        A single path component (no slashes).

    Returns
    -------
    RunGroup or None
        ``None`` when the name does not match :data:`RUN_GROUP_RE`.

    Examples
    --------
    >>> parse_run_group("nope") is None
    True
    """
    match = RUN_GROUP_RE.match(name)
    if match is None:
        return None
    return RunGroup(
        sysname=match.group("sysname"),
        unique_hash=match.group("hash"),
        date_str=match.group("date"),
    )


def strip_group_suffix(node_dir: str, group: RunGroup) -> Optional[str]:
    """Strip the known ``-<sysname>-<hash>-<date>`` tail off a node directory name.

    This is why the run group is parsed *first*: the suffix is then a literal string,
    so a ``sysname`` containing dashes cannot be mis-split.

    Parameters
    ----------
    node_dir : str
        Node directory name, e.g. ``t1_complex-jmc28-a1b2c3d4-2026-06-30``.
    group : RunGroup
        The already-parsed enclosing run group.

    Returns
    -------
    str or None
        The bare node id, or ``None`` when ``node_dir`` does not carry this
        group's suffix.

    Examples
    --------
    >>> group = parse_run_group("my-sys-a1b2c3d4-2026-06-30")
    >>> strip_group_suffix("t1_complex-my-sys-a1b2c3d4-2026-06-30", group)
    't1_complex'
    >>> strip_group_suffix("t1_complex-other-a1b2c3d4-2026-06-30", group) is None
    True
    """
    suffix = group.suffix
    if not node_dir.endswith(suffix):
        return None
    stripped = node_dir[: -len(suffix)]
    return stripped or None


def is_ignored_node_id(node_id: str) -> bool:
    """Return ``True`` for node ids that carry no trial and are known-harmless.

    Examples
    --------
    >>> is_ignored_node_id("s3backup_abfeproduction")
    True
    >>> is_ignored_node_id("t1_complex")
    False
    """
    return node_id.startswith(IGNORED_NODE_PREFIXES)


def parse_node_id(node_id: str) -> Optional[NodeKey]:
    """Parse a bare backup node id under either convention.

    Convention B is tried first because it is the cheaper, anchored pattern and the
    two alternations cannot both match the same string (B requires the id to *start*
    with ``t<digits>_``; A requires it to start with one of three literal prefixes).

    Parameters
    ----------
    node_id : str
        Node id with the run-group suffix already removed
        (see :func:`strip_group_suffix`).

    Returns
    -------
    NodeKey or None
        ``None`` for anything unrecognized, including the deliberately ignored
        ``s3backup_*`` / ``s3results_*`` ids -- callers distinguish the two with
        :func:`is_ignored_node_id`.

    Examples
    --------
    >>> parse_node_id("t0_binder_equil2_rst7").role
    'restart'
    >>> parse_node_id("filterout_binder_dst_trajs_backup_t3_cbfe").leg
    'binder_dst'
    >>> parse_node_id("s3backup_abfeproduction") is None
    True
    """
    match = CONVENTION_B_RE.match(node_id)
    if match is not None:
        return NodeKey(
            node_id=node_id,
            trial=int(match.group("trial")),
            leg=match.group("leg"),
            role=_B_ROLE_BY_TOKEN[match.group("role")],
            convention=CONVENTION_B,
            flow_name=None,
        )

    match = CONVENTION_A_RE.match(node_id)
    if match is not None:
        for group_name, role in _A_ROLE_BY_GROUP.items():
            leg = match.group(group_name)
            if leg is not None:
                return NodeKey(
                    node_id=node_id,
                    trial=int(match.group("trial")),
                    leg=leg,
                    role=role,
                    convention=CONVENTION_A,
                    flow_name=match.group("flow"),
                )
    return None


def parse_node_dir(node_dir: str, group: RunGroup) -> Optional[NodeKey]:
    """Strip ``group``'s suffix off ``node_dir`` and parse what remains.

    Parameters
    ----------
    node_dir : str
        Node directory name as it appears under the run-group prefix.
    group : RunGroup
        The enclosing run group.

    Returns
    -------
    NodeKey or None

    Examples
    --------
    >>> group = parse_run_group("jmc28-a1b2c3d4-2026-06-30")
    >>> parse_node_dir("endpoint_complexfilter_t2_abfernaion-jmc28-a1b2c3d4-2026-06-30", group).trial
    2
    """
    node_id = strip_group_suffix(node_dir, group)
    if node_id is None:
        return None
    return parse_node_id(node_id)


def recover_flow_name(object_name: str, group: RunGroup) -> Optional[str]:
    """Recover the producing flow's name from the captured-script object.

    Convention A carries the flow name in every node id.  Convention B does not, so
    the only in-band source is the bare script object ``BaseS3Backup._stage_script``
    writes next to the node directories.  Its name is
    ``f"{stem}-{backup_name}.{suffix}"`` where ``backup_name`` is
    ``f"{node_id}-{sysname}-{hash}-{date}"`` and the uploader's own ``node_id`` is
    ``f"s3backup_{flow.name}"``.

    The known ``-<sysname>-<hash>-<date>`` tail is stripped first, then everything
    after the **last** ``-s3backup_`` is taken -- which stays unambiguous even when
    the flow name itself contains a dash, and when the captured script's own stem
    happens to contain ``-s3backup_``.

    Parameters
    ----------
    object_name : str
        Basename of the bare object sitting directly under the run-group prefix.
    group : RunGroup
        The enclosing run group.

    Returns
    -------
    str or None
        ``None`` when ``object_name`` is not a captured-script object for this group.

    Examples
    --------
    >>> group = parse_run_group("jmc28-a1b2c3d4-2026-06-30")
    >>> recover_flow_name("run-s3backup_abfeproduction-jmc28-a1b2c3d4-2026-06-30.py", group)
    'abfeproduction'
    >>> recover_flow_name("run-s3backup_my-flow-jmc28-a1b2c3d4-2026-06-30.py", group)
    'my-flow'
    >>> recover_flow_name("unrelated.txt", group) is None
    True
    """
    stem, dot, _suffix = object_name.rpartition(".")
    if not dot:
        return None
    stripped = strip_group_suffix(stem, group)
    if stripped is None:
        return None
    head, marker, flow_name = stripped.rpartition(_SCRIPT_NODE_MARKER)
    if not marker:
        # `_stage_script` falls back to `f"{script_name}-{backup_name}"` when the
        # name has no single dot, and to "pipeline_script.py" when nothing was
        # captured -- in which case the whole stripped name *is* the node id.
        if stripped.startswith(_SCRIPT_NODE_MARKER[1:]):
            return stripped[len(_SCRIPT_NODE_MARKER) - 1 :] or None
        return None
    del head
    return flow_name or None


def looks_like_backup_tree(keys: Iterable[str], prefix: str) -> bool:
    """Return ``True`` when ``keys`` have the post-``b3f1506`` directory shape.

    Used by the deprecated tar-based runners to refuse a modern backup loudly
    instead of finding zero trials in it and returning ``[]``.

    The test is **structural**: at least one key must have two directory components
    under ``prefix``, and both must look like ``<something>-<hash>-<date>``.  A
    legacy archive named ``foo.v2.tar.zst`` therefore cannot false-positive, and
    neither can a legacy tree that merely happens to be nested.

    Parameters
    ----------
    keys : Iterable[str]
        Full S3 object keys.
    prefix : str
        The listing prefix they were collected under.

    Returns
    -------
    bool

    Examples
    --------
    >>> looks_like_backup_tree(
    ...     ["runs/jmc28-a1b2c3d4-2026-06-30/t1_complex-jmc28-a1b2c3d4-2026-06-30/x.nc"],
    ...     "runs",
    ... )
    True
    >>> looks_like_backup_tree(["runs/jmc28_t1_complex.tar.zst"], "runs")
    False
    """
    normalized_prefix = prefix.strip("/")
    for key in keys:
        relative = key
        if normalized_prefix and relative.startswith(normalized_prefix):
            relative = relative[len(normalized_prefix) :]
        relative = relative.strip("/")
        parts = relative.split("/")
        if len(parts) < 3:
            continue
        if _GROUP_SHAPED_RE.match(parts[0]) and _GROUP_SHAPED_RE.match(parts[1]):
            return True
    return False


def unknown_layout_error(node_dirs: Sequence[str], *, group_name: str) -> UnknownBackupLayoutError:
    """Build the :class:`UnknownBackupLayoutError` for a set of unparsable node dirs.

    Parameters
    ----------
    node_dirs : Sequence[str]
        The offending directory names, already stripped of the group suffix where
        possible.
    group_name : str
        The enclosing run group, for the message.

    Returns
    -------
    UnknownBackupLayoutError
        Not raised -- returned, so the caller controls the ``raise ... from`` chain.
    """
    listed = "\n".join(f"  - {name}" for name in sorted(node_dirs))
    return UnknownBackupLayoutError(
        f"{len(node_dirs)} backup node director(ies) under run group '{group_name}' match "
        f"neither node-id convention:\n{listed}\n\n{CONVENTIONS_HELP}\n\n"
        "If this backup came from a flow amberscope does not know about, add its node-id "
        "shape to amberscope.rerun.keys. Pass strict_layout=False to downgrade this to a "
        "warning and continue with the trials that did parse -- but note that the result "
        "will silently be missing whatever those directories held."
    )
