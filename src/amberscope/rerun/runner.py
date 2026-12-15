"""Drive a whole re-analysis: index -> plan -> fetch -> analyze -> publish.

The four stages are separately callable and individually cached, because they fail
for entirely different reasons and a user debugging one should not have to pay for
the others.  :meth:`S3BackupAnalysisRunner.run` is just the four in order.

Overwrite safety
----------------

Pinning ``sysname``, ``hash`` *and* ``date`` is what makes a rerun's output
indistinguishable from a live run's -- and is also exactly what makes it able to
overwrite one.  amberscope pins ``skippable=False`` on every analysis uploader
(``BaseScopeS3AnalysisBackup.__init__``), so ``BaseS3Backup``'s "already in S3" probe
-- which matches node id + filenames across *any* earlier run of the sysname -- never
fires and every planned entry is uploaded.  ``S3Mover.upload`` defaults to
``mode="sync", delete=False``, so a rerun PUTs over live objects at identical keys
**and** leaves behind any stale original it does not reproduce: a silently merged
directory, which is worse than a clean overwrite because it still looks complete.

Three independent layers, in the order they fire:

1. **A distinct destination by default.**  ``--s3-analysis-url s3://bucket/analysis``
   publishes under ``s3://bucket/analysis/rerun/``.  The prefix is caller-chosen in a
   live run too, so a reader pointed at the sub-prefix sees exactly a live run's
   structure.  ``rerun_subprefix=None`` opts out.  This guard costs nothing.
2. **A pre-flight existence check.**  ``list_objects_v2`` on the composed group prefix
   *before* anything is launched, aborting with the offending keys unless
   ``allow_overwrite=True``.  Deliberately at the runner level and not via
   ``_try_and_skip``, which fires inside ``_run`` -- after the analysis has already run.
3. **A marker that travels with the data.**  ``S3Config(metadata=...)`` is real and
   plumbed all the way to ``extra_args["Metadata"]``, so every uploaded object carries
   ``amberscope-rerun=1``, the source backup URL, the execution date, and where the
   flow name came from.  Invisible to key-grammar readers, free to ``HEAD``.

A fourth marker rides in the captured script object, which this module also has to
override for **correctness**: ``infer_invocation_script`` excludes only frames under
*amberstudio's* root, so with no override ``scopererun`` would capture an amberscope
source file and upload it as "the invocation script".

Sweeping a whole campaign
-------------------------

The atom of a run is not a run group but a :class:`RerunUnit` -- a
``(run group, leg partition)`` pair.  A CBFE campaign of 24 edges is 72 of them,
because CBFE's ``complex`` leg is dual-topology while ``binder_src`` / ``binder_dst``
each hold one ligand, and ``inject_analysis`` takes a single flat ligand list per
call.  Three consequences, all of them here rather than in the flow:

* **Each unit gets its own ``cwd`` and its own sub-prefix.**  Not cosmetic:
  ``scope_trial_collect`` / ``scope_trial_report`` are fixed node ids with no leg
  component, so a shared ``cwd`` collides on disk and a shared prefix collides in S3.
* **The aggregate is capped before anything moves.**  ``--analysis default`` over a
  whole CBFE backup is essentially the whole backup (~90 GB was measured on the
  campaign this was built for), so :attr:`S3BackupAnalysisRunner.max_total_bytes` is
  checked once every unit has been planned -- which happens on ``--dry-run`` too.
* **One bad unit does not discard the other 71.**  A sweep over several run groups keeps
  going by default, collects :class:`RerunFailure` per unit, and reports them at the end;
  a run over one group stays fail-fast for debuggability, auto-partitioning or not.

Local disk
----------

A unit's staged tree is reaped as soon as its analysis is **verified** in S3, so peak
local usage is one unit rather than the whole sweep.  ``--max-total-bytes`` cannot do
this job: it refuses to start an oversized sweep and frees nothing once one is running.

Verification takes two checks, because neither is enough alone:

1. **The uploader's own status.**  ``BaseScheduler.launch`` keeps a failed node
   ``FAILED``, marks a node it never ran because an upstream failure poisoned its
   system ``CANCELLED``, and raises :class:`~amberstudio.primitives.PipelineRunError`
   only for a failed ``fails_system=True`` node; an analysis node (``fails_system=False``,
   every node here) failing alone ends the run normally.  ``_analyze_one`` therefore
   copies ``scheduler.failures`` (a ``FailureLedger``) onto
   :attr:`RerunResult.node_failures` after every launch.  When there is any failure and
   the unit has a ``ScopeRerunS3AnalysisBackup`` node that did not end ``COMPLETED``, it raises,
   so the unit fails -- or, in a keep-going sweep, lands on
   :attr:`S3BackupAnalysisRunner.failures` without stopping the others.  Otherwise
   the unit is kept as a *partial* result (no uploader means no ``s3_analysis_url``,
   whose output stays local either way).
2. **A destination listing** (:meth:`S3BackupAnalysisRunner.unpublished_node_ids`).  A
   completed uploader still uploads only what its inputs produced: an analysis node
   that failed upstream of it leaves no directory, and the listing is what names it.

The two halves of the tree are therefore treated differently, and only one of them
depends on those checks:

* ``__trials__`` is a verbatim copy of the source backup, re-derivable by re-running.
  It is dropped whatever happened -- including for a unit that failed, which is where a
  keep-going sweep would otherwise accumulate the most bytes.
* Everything else is the analysis output, and it is dropped **only** once the uploader
  COMPLETED and every id in :attr:`RerunResult.node_ids` has been seen at the
  destination.  With no ``s3_analysis_url``, with a key missing, or on a raising unit,
  it stays and the retained path is logged.

``keep_local=True`` disables all of it.  See :meth:`S3BackupAnalysisRunner._reap_unit`.
"""

from __future__ import annotations

import logging
import shlex
from dataclasses import dataclass, field
from datetime import datetime, timezone
from logging import Logger
from pathlib import Path
from typing import Any, Iterable, Mapping, Optional, Sequence, Union

from amberstudio import Pipeline
from amberstudio.primitives import PipelineRunError, build_version_comment
from amberstudio.schedulers import ReferenceScheduler
from amberstudio.worknodes import WorkNodeStatus

from amberscope.injection.spec import AnalysisSpec, LigandTarget
from amberscope.worknodes.s3analysis import ScopeRerunS3AnalysisBackup

from .fetch import DownloadPlan, build_download_plan, roles_for, run_download_plan
from .index import (
    BackupGroup,
    BackupIndex,
    BackupNode,
    FlowName,
    index_backup_url,
    summarize,
)
from .ligands import LegPartition, check_edge_ligands, check_leg_ligand_scope, partition_legs_for_ligands
from .reap import prune_empty_parents, reap_tree
from .stage import StagedRun, run_group_cwd, stage_run_group, trials_root_for

try:
    from amberstudio.execution import S3Config, S3Mover, S3URL
except ImportError:  # pragma: no cover - optional dependency
    S3Config = S3Mover = S3URL = None  # type: ignore[assignment,misc]

__all__ = (
    "DEFAULT_ANALYSIS_MAX_CORES",
    "DEFAULT_MAX_TOTAL_BYTES",
    "DEFAULT_RERUN_SUBPREFIX",
    "DUAL_TOPOLOGY_DIRNAME",
    "HAS_S3_SUPPORT",
    "MISSING_S3_MSG",
    "RerunDestinationExistsError",
    "RerunFailure",
    "RerunResult",
    "RerunTooLargeError",
    "RerunUnit",
    "S3BackupAnalysisRunner",
    "SCRIPT_OBJECT_NAME",
    "build_creation_script",
    "close_logger",
    "close_pipeline_loggers",
    "compose_analysis_url",
    "human_bytes",
    "validate_states",
)

logger = logging.getLogger(__name__)

#: Whether the optional boto3/S3 stack is importable at all.
HAS_S3_SUPPORT: bool = S3Mover is not None

MISSING_S3_MSG = "scopererun requires boto3, which is not installed. Install it with: pip install amberscope[aws]"

#: Appended to ``--s3-analysis-url`` unless the caller opts out.  See layer 1 above.
DEFAULT_RERUN_SUBPREFIX = "rerun"

#: Aggregate download budget for one invocation, in bytes (50 GiB).
#:
#: Deliberately a *default*, not a suggestion.  A whole-campaign CBFE sweep with the
#: default analysis preset plans ~90 GB -- essentially the entire backup -- and the
#: only place that is cheap to notice is before the first byte moves.  The cap is
#: aggregate over every ``(run group x leg partition)`` unit, because a per-unit cap
#: would pass 72 times and still pull 90 GB.
DEFAULT_MAX_TOTAL_BYTES: int = 50 * 1024**3

#: Default scheduler core budget for the analysis pipelines.
#:
#: **Derived from** ``AnalysisSpec.contacts_cores`` rather than restated as a
#: literal, because that is the whole reason it is not ``1``.  ``_contacts`` is
#: ``@requires("protein", "ligand")``, so ``--analysis default`` puts a ProLIF node
#: declaring ``compute=ResourceRequest(cores=4)`` on every **complex** leg -- and the
#: scheduler refuses a request that can never fit its ``max_cores``
#: (``BaseScheduler._check_declared`` raises "... Lower the node's `compute` request or
#: give the scheduler more max_cores/max_gpus.") for a budget of ``1``.
#:
#: A default that cannot schedule the *default* analysis is a trap, and it is not a
#: hypothetical one: it cost a 33-edge CBFE campaign sweep its entire complex leg
#: while both binder legs -- where the factory is gated out for want of a protein --
#: published normally, so the run looked two-thirds successful.
DEFAULT_ANALYSIS_MAX_CORES: int = AnalysisSpec.contacts_cores

#: Staging subdirectory for the dual-topology partition of a split run group.
#:
#: Named for the leg CBFE actually puts both ligands on; its siblings are named
#: ``binder_src`` / ``binder_dst`` after theirs.
DUAL_TOPOLOGY_DIRNAME = "complex"

_BYTE_UNITS = ("B", "KiB", "MiB", "GiB", "TiB", "PiB")

#: The captured-script object name.
#:
#: **Exactly one dot.**  ``BaseS3Backup._stage_script`` does
#: ``stem, suffix = script_name.split(".")`` -- an unpack into exactly two -- so a
#: second dot raises ``ValueError``, is caught, and silently drops the ``.py`` tail,
#: leaving an object nothing recognizes as Python.
SCRIPT_OBJECT_NAME = "scopererun.py"

#: The two symbolic windows a backup can always resolve.
_SYMBOLIC_STATES = ("first", "last")


# ---------------------------------------------------------------------------
# Scheduler failures
# ---------------------------------------------------------------------------


def _describe_failures(pipeline: Any) -> list[str]:
    """Return one line per failure in ``pipeline.scheduler.failures``.

    ``BaseScheduler.launch`` rebuilds its ``FailureLedger`` on every launch, so after
    it returns or raises the ledger holds exactly that run's failures.  A scheduler that never launched has no ledger; that yields ``[]``.

    Parameters
    ----------
    pipeline : Any
        Anything exposing ``scheduler``.

    Returns
    -------
    list[str]
        ``NodeFailure.describe()`` of each recorded failure, in order.
    """
    ledger = getattr(getattr(pipeline, "scheduler", None), "failures", None)
    if ledger is None:
        return []
    return [failure.describe() for failure in ledger.failures]


# ---------------------------------------------------------------------------
# Logger teardown
# ---------------------------------------------------------------------------


def close_pipeline_loggers(pipeline: Any) -> None:
    """Close file-backed log handlers created by a nested trial pipeline.

    Hoisted verbatim out of
    ``amberscope.flows.trajectoryanalysis.S3TarZekeAnalysisRunner._close_pipeline_loggers``,
    which now delegates here, so both the deprecated tar runners and the rerun runner
    share one implementation.

    A runner constructs one short-lived pipeline per run group.  Each creates a
    pipeline logger plus a file-backed ``node_logger`` per work node
    (``amberstudio/src/amberstudio/worknodes/worknodesdecorators.py:83-92`` adds a
    ``FileHandler`` per node run and never closes it).  Left attached, repeated
    processing exhausts the process file-descriptor limit.

    Note that FD growth is per **node run**, not per pipeline, so decomposing a run
    into one pipeline per group rather than per trial *raises* peak FDs -- bounded by
    what the original live run held open, which is why it is acceptable.

    It also strips handlers off the **global** ``amberstudio`` logger, since
    ``Pipeline.logger`` is that logger: that is the only reason a second pipeline's
    ``set_logger`` attaches to its own log file instead of appending to the first's.
    Keep the call.

    Parameters
    ----------
    pipeline : Any
        Anything exposing ``logger`` and ``flow.nodes``.
    """
    seen_logger_ids: set[int] = set()
    close_logger(getattr(pipeline, "logger", None), seen_logger_ids)

    flow = getattr(pipeline, "flow", None)
    nodes = getattr(flow, "nodes", []) if flow is not None else []
    for node in nodes:
        close_logger(getattr(node, "node_logger", None), seen_logger_ids)


def close_logger(log: Any, seen_logger_ids: set[int]) -> None:
    """Flush, close, and detach every handler from ``log`` exactly once.

    Parameters
    ----------
    log : Any
        A :class:`logging.Logger`, or anything else (ignored).
    seen_logger_ids : set[int]
        Mutated in place; guards against visiting one logger twice when several
        nodes share it.
    """
    if not isinstance(log, Logger):
        return
    logger_id = id(log)
    if logger_id in seen_logger_ids:
        return
    seen_logger_ids.add(logger_id)

    for handler in list(log.handlers):
        try:
            handler.flush()
        except Exception:
            pass
        try:
            handler.close()
        except Exception:
            pass
        try:
            log.removeHandler(handler)
        except Exception:
            pass


# ---------------------------------------------------------------------------
# Errors and results
# ---------------------------------------------------------------------------


class RerunDestinationExistsError(RuntimeError):
    """The composed analysis prefix already holds objects.

    Raised by the pre-flight check, before any pipeline is built.  ``S3Mover.upload``
    is ``mode="sync", delete=False``, so proceeding would merge the rerun's objects
    into whatever is already there and leave the survivors looking like part of one
    coherent result.
    """


class RerunTooLargeError(RuntimeError):
    """The planned sweep would download more than the aggregate byte budget.

    Raised from :meth:`S3BackupAnalysisRunner.plan`, so it fires on ``--dry-run``
    and before any object is fetched.  Not a bug and not a layout problem: the
    invocation is simply bigger than the operator asked to allow, and the message
    names both the number and the flag that raises it.
    """


@dataclass(frozen=True)
class RerunUnit:
    """One ``(run group, leg partition)`` pair -- the atom a run iterates over.

    A run group with no ligand split produces exactly one unit whose partition
    carries every selected leg and an empty :attr:`LegPartition.suffix`, which is
    what keeps an ABFE/RBFE rerun's paths and keys bit-identical to what they were
    before partitioning existed.

    Attributes
    ----------
    group : BackupGroup
        The indexed run group.
    partition : LegPartition
        The legs and ligands this unit analyses.
    split : bool
        Whether the group produced more than one unit.  It is *not* derivable from
        the suffix alone: the dual-topology partition of a split group also carries
        the empty suffix, and it still needs its own staging directory.
    """

    group: BackupGroup
    partition: LegPartition
    split: bool = False

    @property
    def key(self) -> str:
        """``<group name><partition suffix>`` -- this unit's identity in every dict.

        Equal to the run-group name for an unsplit run, so the plan/stage mappings
        keep the keys they had before.
        """
        return f"{self.group.name}{self.partition.suffix}"

    @property
    def subdir(self) -> Optional[str]:
        """The staging subdirectory, or ``None`` when the group was not split."""
        if not self.split:
            return None
        return self.partition.suffix.lstrip("_") or DUAL_TOPOLOGY_DIRNAME


@dataclass(frozen=True)
class RerunFailure:
    """One unit that failed while the rest of the sweep kept going.

    Attributes
    ----------
    unit : str
        :attr:`RerunUnit.key`.
    group_name : str
        The run group, for an operator re-running just that edge.
    error : str
        ``"<ExceptionType>: <message>"``.  A string rather than the exception, so a
        summary is printable without re-raising and a result is picklable.
    """

    unit: str
    group_name: str
    error: str


@dataclass
class RerunResult:
    """What one ``(run group, leg partition)`` unit produced.

    Attributes
    ----------
    group_name : str
        ``<sysname>-<hash>-<date>``, reproduced verbatim from the source backup.
    sysname, unique_hash, date_str : str
        The pinned components of :attr:`group_name`.
    flow_name : FlowName
        The reconstructed producing-flow name *and* how it was reconstructed.
    cwd : Path
        The pipeline working directory.
    node_ids : list[str]
        Ids of every node whose outputs reach the uploader -- i.e. the published
        key set, minus the run-group prefix and the bare script object.
    analysis_url : str or None
        The composed destination, including the ``rerun/`` sub-prefix and this
        partition's own suffix.
    trials : list[tuple[int, str]]
        The ``(trial, leg)`` pairs analysed.
    skipped_trials : list[tuple[int, str]]
        Pairs dropped by ``strict_trials=False``.
    launched : bool
        ``False`` for a dry run.
    partition_suffix : str
        ``""`` unless the run group was split into ligand-coherent leg partitions.
    legs : list[str]
        The legs this unit analysed.
    node_failures : list[str]
        One line per worknode failure the scheduler recorded
        (``NodeFailure.describe()``), when nodes failed but the unit was kept: its
        uploader still COMPLETED, or it has none.  Non-empty means the unit produced a
        **partial** analysis.
    uploader_completed : bool
        The ``ScopeRerunS3AnalysisBackup`` node ended ``COMPLETED``.  ``False`` for a
        dry run and for a run with no ``s3_analysis_url`` (there is no uploader).
    published_verified : bool
        The uploader COMPLETED and every id in :attr:`node_ids` was found at the
        destination after the launch.
        ``False`` also covers "not checked": a dry run, or a run with no
        ``s3_analysis_url`` to check against.
    local_removed : bool
        :attr:`cwd` was reaped.  When ``False``, :attr:`cwd` still holds the analysis
        output -- which for a run without an ``s3_analysis_url`` is the only copy of
        it, so a caller reporting where the results are must read this.
    freed_bytes : int
        Local bytes released for this unit, downloads included.  Nonzero even when
        :attr:`local_removed` is ``False``, because ``__trials__`` is reaped either way.
    """

    group_name: str
    sysname: str
    unique_hash: str
    date_str: str
    flow_name: FlowName
    cwd: Path
    node_ids: list[str] = field(default_factory=list)
    analysis_url: Optional[str] = None
    trials: list[tuple[int, str]] = field(default_factory=list)
    skipped_trials: list[tuple[int, str]] = field(default_factory=list)
    launched: bool = False
    partition_suffix: str = ""
    legs: list[str] = field(default_factory=list)
    node_failures: list[str] = field(default_factory=list)
    uploader_completed: bool = False
    published_verified: bool = False
    local_removed: bool = False
    freed_bytes: int = 0

    @property
    def unit_key(self) -> str:
        """``<group name><partition suffix>``; see :attr:`RerunUnit.key`."""
        return f"{self.group_name}{self.partition_suffix}"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def compose_analysis_url(base_url: str, subprefix: Optional[str] = DEFAULT_RERUN_SUBPREFIX) -> str:
    """Append the rerun sub-prefix to a caller-supplied analysis URL.

    Parameters
    ----------
    base_url : str
        ``s3://bucket/prefix``.
    subprefix : str or None, default ``"rerun"``
        ``None`` (or empty) publishes straight into ``base_url``, which is the
        opt-out and *will* collide with a live run's keys.

    Returns
    -------
    str

    Examples
    --------
    >>> compose_analysis_url("s3://bucket/analysis")
    's3://bucket/analysis/rerun'
    >>> compose_analysis_url("s3://bucket/analysis/", "reanalysis")
    's3://bucket/analysis/reanalysis'
    >>> compose_analysis_url("s3://bucket/analysis", None)
    's3://bucket/analysis'
    """
    trimmed = base_url.rstrip("/")
    if not subprefix:
        return trimmed
    return f"{trimmed}/{subprefix.strip('/')}"


def human_bytes(size: int) -> str:
    """Render a byte count with a binary prefix, for logs and error messages.

    Binary (``KiB``) rather than decimal (``kB``) because
    :data:`DEFAULT_MAX_TOTAL_BYTES` is a power of two and the two must agree: a cap
    reported as "50 GB" that trips at 53,687,091,200 bytes is a message that costs
    its reader a calculation.

    Parameters
    ----------
    size : int
        A byte count.

    Returns
    -------
    str

    Examples
    --------
    >>> human_bytes(0)
    '0 B'
    >>> human_bytes(1536)
    '1.5 KiB'
    >>> human_bytes(50 * 1024**3)
    '50.0 GiB'
    """
    value = float(size)
    index = 0
    while abs(value) >= 1024.0 and index < len(_BYTE_UNITS) - 1:
        value /= 1024.0
        index += 1
    if index == 0:
        return f"{int(value)} B"
    return f"{value:.1f} {_BYTE_UNITS[index]}"


def validate_states(states: Sequence[Union[str, float]], available: Sequence[str], *, where: str) -> None:
    """Reject a requested window a backup cannot possibly resolve.

    A backup holds **only the endpoint lambdas** -- ``FilterStates(endpoints=True)``
    is what fed the uploader -- so an explicit intermediate value has nothing to slice.
    Without this check it fails inside ``ScopeStateSlice.resolve_state_key`` at run
    time, after every object has been downloaded and staged.

    Parameters
    ----------
    states : Sequence[str or float]
        As passed to :func:`~amberscope.injection.inject.inject_analysis`.
    available : Sequence[str]
        The lambda labels actually present, e.g. ``("0.00000", "1.00000")``.
    where : str
        Identifies the trial in the error message.

    Raises
    ------
    ValueError
        If ``states`` is empty, or names a lambda that is not available.

    Examples
    --------
    >>> validate_states(("first", "last"), ("0.00000", "1.00000"), where="t0_complex")
    >>> validate_states((0.5,), ("0.00000", "1.00000"), where="t0_complex")
    Traceback (most recent call last):
        ...
    ValueError: t0_complex: requested lambda window 0.5 is not in the backup...
    """
    if not states:
        raise ValueError(f"{where}: `states` is empty, so no analysis window would be sliced.")
    if not available:
        raise ValueError(f"{where}: the staged trial has no trajectory window at all.")

    numeric_available = {float(label): label for label in available}
    for state in states:
        if isinstance(state, str) and state.lower() in _SYMBOLIC_STATES:
            continue
        try:
            value = float(state)
        except (TypeError, ValueError) as exc:
            raise ValueError(
                f"{where}: `states` entries must be 'first', 'last', or a lambda value. Got: {state!r}"
            ) from exc
        if value not in numeric_available:
            raise ValueError(
                f"{where}: requested lambda window {state} is not in the backup. "
                f"Available: {', '.join(available)}. An S3 backup only carries the endpoint "
                "windows -- non-endpoint trajectories were never uploaded -- so intermediate "
                "lambdas cannot be re-analysed."
            )


def build_creation_script(
    *,
    source_url: str,
    group_name: str,
    sysname: str,
    unique_hash: str,
    date_str: str,
    flow_name: FlowName,
    node_ids: Sequence[str],
    argv: Sequence[str],
) -> str:
    """Build the captured-script text uploaded beside the analysis output.

    Overriding the captured script is **required for correctness, not polish**:
    ``infer_invocation_script`` excludes only frames under *amberstudio's* package
    root, so an unoverridden capture would pick an amberscope source file and publish
    it as the invocation script.

    The content is valid Python -- the S3 key ends in ``.py`` -- and doubles as the
    third overwrite marker: it records the source backup URL, the resolved
    ``(sysname, hash, date)``, the reconstructed flow name **and its provenance**, and
    the exact argv.

    Parameters
    ----------
    source_url : str
        The ``s3://`` backup this was re-analysed from.
    group_name, sysname, unique_hash, date_str : str
        The pinned run-group identity.
    flow_name : FlowName
        Reconstructed name plus its source.
    node_ids : Sequence[str]
        The published node-id set, for a reader diffing against a live run.
    argv : Sequence[str]
        The invocation, already split.

    Returns
    -------
    str
        Valid Python; ``compile()``-able.
    """
    version_comment = build_version_comment(_amberscope_version(), Path(__file__).resolve())
    executed_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    command = shlex.join(list(argv)) if argv else "<library call>"
    listed_nodes = "\n".join(f"    {node_id!r}," for node_id in sorted(node_ids))
    return f'''"""Re-analysis of an amberstudio S3 backup, published by `scopererun`.

Source backup : {source_url}
Run group     : {group_name}
System        : {sysname}
Unique hash   : {unique_hash}      (pinned from the source backup, not generated)
Backup date   : {date_str}         (pinned from the source backup, not today)
Producing flow: {flow_name.name}   (recovered from: {flow_name.source})
Executed at   : {executed_at}

The run group above is reproduced verbatim so this output is joinable to the backup
it came from. Non-endpoint lambda windows are absent from every backup, and
`RunConfigFile` is absent too -- so `timask`/`scmask` are NOT recoverable from this
data, and no analysis here depends on them.
"""

{version_comment}

SOURCE_BACKUP_URL = {source_url!r}
RUN_GROUP = {group_name!r}
SYSNAME = {sysname!r}
UNIQUE_HASH = {unique_hash!r}
BACKUP_DATE = {date_str!r}
FLOW_NAME = {flow_name.name!r}
FLOW_NAME_SOURCE = {flow_name.source!r}
EXECUTED_AT = {executed_at!r}

ARGV = {list(argv)!r}

PUBLISHED_NODE_IDS = [
{listed_nodes}
]


def main() -> int:
    """Re-run exactly this re-analysis."""
    from amberscope.cli.rerun import main as _main

    return _main(ARGV)


if __name__ == "__main__":
    raise SystemExit(main())

# Reproduce with:
#   {command}
'''


def _amberscope_version() -> str:
    """Return amberscope's version, or a placeholder when it is not installed."""
    try:
        from amberscope import __version__

        return str(__version__)
    except Exception:  # pragma: no cover - only on a broken install
        return "unknown"


def _as_group_names(group: Optional[Union[str, Sequence[str]]]) -> Optional[tuple[str, ...]]:
    """Normalize the ``group`` argument to a tuple of names, or ``None`` for "all".

    A bare string is one name, not four characters -- ``str`` is a ``Sequence[str]``,
    so the ordinary ``tuple(...)`` would turn ``"jmc28-…"`` into a per-character
    selection that then fails with an unhelpful ``KeyError`` on ``'j'``.
    """
    if group is None:
        return None
    if isinstance(group, str):
        return (group,)
    names = tuple(group)
    return names or None


def _nodes_for_partition(nodes: Sequence[BackupNode], partition: LegPartition) -> list[BackupNode]:
    """Return the node directories belonging to one partition's legs.

    An unsplit partition holds every selected leg, so this is the identity on the
    single-pipeline path.
    """
    wanted = set(partition.legs)
    return [node for node in nodes if node.key is not None and node.key.leg in wanted]


# ---------------------------------------------------------------------------
# The runner
# ---------------------------------------------------------------------------


class S3BackupAnalysisRunner:
    """Re-analyse an ``s3_backup_url`` backup and publish like a normal run.

    Parameters
    ----------
    s3_backup_url : str
        ``s3://bucket/prefix`` holding one or more ``<sysname>-<hash>-<date>/``
        run groups.
    output_root : Path
        Where run groups are staged.  One subdirectory per group.
    spec : AnalysisSpec, optional
        Defaults to ``AnalysisSpec.default()``.
    states : Sequence[str or float], default ``("first", "last")``
        Validated against each trial's actual windows before anything is staged.
    group : str or Sequence[str], optional
        Restrict to these run groups by name.  Default: every group found.  A bare
        string is accepted for the one-group case, which is what it was before a
        sweep could name several.
    exclude_groups : Iterable[str], optional
        Run groups to skip, applied *after* ``group``.  Together the two are what
        lets a 24-edge sweep be resumed or narrowed without falling back to hand-
        written per-edge invocations.
    trials, legs : Iterable, optional
        Restrict the ``(trial, leg)`` selection.
    flow_name : str, optional
        Override the reconstructed producing-flow name.  Wins over both in-band
        sources, because a caller passing it has looked at the tree.
    need_trajectories : bool, default True
        ``False`` skips every endpoint ``.nc`` -- the cheap path for a
        replica-exchange-only rerun.
    need_restarts : bool, default False
        See :func:`~amberscope.rerun.fetch.roles_for`; off because the bulk node
        already carries a colliding per-lambda ``.rst7`` set.
    s3_analysis_url : str, optional
        Destination for the analysis output.  ``None`` runs the analysis without
        publishing it.
    rerun_subprefix : str or None, default ``"rerun"``
        Appended to ``s3_analysis_url``.  ``None`` publishes into the live run's
        own prefix -- see the module docstring.
    allow_overwrite : bool, default False
        Skip the pre-flight existence check.
    s3_client, s3_mover, s3_analysis_mover : Any, optional
        Injected for testing; nothing here imports boto3 when they are supplied.
    strict_layout : bool, default True
        Raise on a node directory matching neither convention.
    strict_trials : bool, default True
        Raise on a staged trial missing a topology or a trajectory.
    target : {"protein", "nucleic"}, default ``"protein"``
    analysis_max_cores : int, default :data:`DEFAULT_ANALYSIS_MAX_CORES`
        Scheduler core budget. Must be at least the largest ``compute.cores`` any
        factory in ``spec`` declares, or that node can never be scheduled and takes its
        whole unit down -- see :data:`DEFAULT_ANALYSIS_MAX_CORES` for the case that matters.
    collect, report, fails_system, skippable, link_trajectory, wnid_prefix
        Forwarded to :class:`~amberscope.flows.rerun.ScopeRerunFlow`.
    ligands : Sequence[LigandTarget], default ``()``
        Forwarded to :class:`~amberscope.flows.rerun.ScopeRerunFlow`, and from there
        to ``inject_analysis``: every ``@per_ligand`` factory runs once per entry.
        A backup carries no ``RunConfigFile``, so this cannot be inferred from the
        data -- see :func:`~amberscope.injection.inject.dual_topology_ligands` for
        the dual-topology pair.  The default ``()`` reproduces the previous graph.
    allow_pooled_ligands : bool, default False
        Skip the edge-without-ligands refusal
        (:func:`~amberscope.rerun.ligands.check_edge_ligands`) and analyse an edge
        with one pooled, unlabeled ligand series.  Does **not** relax the
        single-ligand-leg refusal, which has no legitimate use.
    auto_legs : bool, default True
        Split a selection that mixes a dual-topology leg with a single-ligand CBFE
        leg into one unit per ligand-coherent partition
        (:func:`~amberscope.rerun.ligands.partition_legs_for_ligands`), instead of
        refusing it.  ``False`` restores the refusal verbatim
        (:func:`~amberscope.rerun.ligands.check_leg_ligand_scope`).

        The default is what makes a CBFE campaign re-analyzable in one invocation,
        and it is safe to default *on* because the only invocations whose behaviour
        it changes are the ones that exit 1 today.
    max_total_bytes : int or None, default :data:`DEFAULT_MAX_TOTAL_BYTES`
        Aggregate download budget across every unit, checked once planning is done.
        ``None`` removes the cap.
    keep_local : bool, default False
        Leave every staged tree under ``output_root`` in place.  The default reaps each
        unit once its analysis is verified at the destination, which is what bounds a
        90 GB sweep to one unit's worth of disk -- see the module docstring for the
        retention rules and :meth:`_reap_unit` for the mechanics.  ``True`` is the
        pre-reap behaviour, for an operator who wants to inspect the tree.
    keep_going : bool, optional
        Continue after a unit fails, collecting :class:`RerunFailure` on
        :attr:`failures` instead of raising.  ``None`` (the default) resolves to
        ``True`` when more than one **run group** is selected and ``False`` otherwise
        -- one bad edge must not discard 23 good ones, but a run narrowed to a single
        edge is being debugged and should raise where it broke.  Counted over groups,
        not units, so auto-partitioning one edge into three legs stays fail-fast.
    ignore_checkpoint, validate_checkpoint : bool
        Forwarded to :class:`~amberstudio.pipeline.Pipeline`.
    dry_run : bool, default False
        Index, plan and report -- download nothing, launch nothing.
    argv : Sequence[str], optional
        Recorded in the captured script object.
    node_logger : logging.Logger, optional

    Attributes
    ----------
    failures : list[RerunFailure]
        Populated by :meth:`analyze` when ``keep_going`` is in effect.  Empty means
        every unit succeeded; a caller returning an exit code should check it.

    Raises
    ------
    ImportError
        If boto3 is unavailable and no client/mover was injected.

    Examples
    --------
    >>> runner = S3BackupAnalysisRunner(  # doctest: +SKIP
    ...     s3_backup_url="s3://bucket/backup",
    ...     output_root=Path("./rerun"),
    ...     spec=AnalysisSpec.rem(),
    ...     need_trajectories=False,
    ... )
    >>> results = runner.run()  # doctest: +SKIP
    """

    def __init__(
        self,
        *,
        s3_backup_url: str,
        output_root: Path,
        spec: Optional[AnalysisSpec] = None,
        states: Sequence[Union[str, float]] = ("first", "last"),
        group: Optional[Union[str, Sequence[str]]] = None,
        exclude_groups: Optional[Iterable[str]] = None,
        trials: Optional[Iterable[int]] = None,
        legs: Optional[Iterable[str]] = None,
        flow_name: Optional[str] = None,
        need_trajectories: bool = True,
        need_restarts: bool = False,
        s3_analysis_url: Optional[str] = None,
        rerun_subprefix: Optional[str] = DEFAULT_RERUN_SUBPREFIX,
        allow_overwrite: bool = False,
        s3_client: Optional[Any] = None,
        s3_mover: Optional[Any] = None,
        s3_analysis_mover: Optional[Any] = None,
        strict_layout: bool = True,
        strict_trials: bool = True,
        target: str = "protein",
        analysis_max_cores: int = DEFAULT_ANALYSIS_MAX_CORES,
        collect: bool = True,
        report: bool = True,
        skippable: bool = True,
        fails_system: bool = False,
        link_trajectory: str = "auto",
        wnid_prefix: str = "scope",
        ignore_checkpoint: bool = True,
        validate_checkpoint: bool = False,
        ligands: Sequence[LigandTarget] = (),
        allow_pooled_ligands: bool = False,
        auto_legs: bool = True,
        max_total_bytes: Optional[int] = DEFAULT_MAX_TOTAL_BYTES,
        keep_local: bool = False,
        keep_going: Optional[bool] = None,
        dry_run: bool = False,
        argv: Optional[Sequence[str]] = None,
        node_logger: Optional[logging.Logger] = None,
    ) -> None:
        if not HAS_S3_SUPPORT and (s3_client is None or s3_mover is None):
            raise ImportError(MISSING_S3_MSG)

        self.s3_backup_url = s3_backup_url
        # Resolved, never stored relative. `output_root` becomes `Pipeline.cwd`, every node's
        # `work_dir` (`setup_workdir` is a bare `Path(cwd) / node_out_dir`), and every
        # `ScopeRerunSource.trial_dir`. A relative root leaves all of those relative, and a
        # node that resolves one against anything other than the launching process's cwd
        # re-creates the whole `<root>/<group>/<sysname>/` tree *inside* its own work_dir.
        self.output_root = Path(output_root).resolve()
        self.spec = AnalysisSpec.default() if spec is None else spec
        self.states = tuple(states)
        # Normalized to a tuple so `--group` can be repeated; a bare string still
        # means one group, which is what every existing library caller passes.
        self.group = _as_group_names(group)
        self.exclude_groups = frozenset(exclude_groups or ())
        self.trials = None if trials is None else sorted(set(trials))
        self.legs = None if legs is None else sorted(set(legs))
        self.flow_name = flow_name
        self.need_trajectories = need_trajectories
        self.need_restarts = need_restarts
        self.s3_analysis_url = s3_analysis_url
        self.rerun_subprefix = rerun_subprefix
        self.allow_overwrite = allow_overwrite
        self.strict_layout = strict_layout
        self.strict_trials = strict_trials
        self.target = target
        self.analysis_max_cores = analysis_max_cores
        self.collect = collect
        self.report = report
        self.skippable = skippable
        self.fails_system = fails_system
        self.link_trajectory = link_trajectory
        self.wnid_prefix = wnid_prefix
        self.ligands = tuple(ligands)
        self.allow_pooled_ligands = allow_pooled_ligands
        self.auto_legs = auto_legs
        self.max_total_bytes = max_total_bytes
        self.keep_local = keep_local
        self.keep_going = keep_going
        self.ignore_checkpoint = ignore_checkpoint
        self.validate_checkpoint = validate_checkpoint
        self.dry_run = dry_run
        self.argv = list(argv) if argv is not None else []
        self.node_logger = node_logger if node_logger is not None else logger
        self.failures: list[RerunFailure] = []

        self._s3_client = s3_client
        self._s3_mover = s3_mover
        self._s3_analysis_mover = s3_analysis_mover
        self._index: Optional[BackupIndex] = None
        self._plans: Optional[dict[str, DownloadPlan]] = None
        self._units: Optional[list[RerunUnit]] = None
        # Keyed by `RerunUnit.key` and filled incrementally, so `analyze()` can stage
        # one unit at a time (a 90 GB sweep must not download everything before the
        # first analysis runs) while `fetch()` keeps meaning "stage them all".
        self._staged: dict[str, StagedRun] = {}

    # -- S3 plumbing ------------------------------------------------------

    def _mover(self) -> Any:
        """Return the injected mover, or build one lazily."""
        if self._s3_mover is None:  # pragma: no cover - needs boto3
            self._s3_mover = S3Mover(self.s3_backup_url)
        return self._s3_mover

    def _client(self) -> Any:
        """Return the injected client, or the mover's."""
        if self._s3_client is None:
            self._s3_client = self._mover().s3_client
        return self._s3_client

    def _analysis_client(self) -> Any:
        """Return the client that reads the *analysis* destination.

        The pre-flight overwrite check must interrogate the same endpoint the upload will
        write to.  When an analysis mover is injected it may carry its own ``S3Config``
        (region / ``endpoint_url``), so binding the check to the *backup* client would let
        it clear a prefix on one endpoint while :class:`ScopeRerunS3AnalysisBackup` PUTs to
        another -- the guard would pass and still overwrite a live run's output.  Falling
        back to the backup client is correct for the ordinary single-account case, where
        one client addresses both buckets.
        """
        mover = self._s3_analysis_mover
        client = getattr(mover, "s3_client", None) if mover is not None else None
        return client if client is not None else self._client()

    # -- stage 1: index ---------------------------------------------------

    def index(self) -> BackupIndex:
        """List the backup prefix and group it into run groups.

        Returns
        -------
        BackupIndex

        Raises
        ------
        FileNotFoundError
            When the prefix holds no objects at all.
        UnknownBackupLayoutError
            When ``strict_layout`` and a node directory matches neither convention.
        """
        if self._index is None:
            self._index = index_backup_url(
                self._client(),
                self.s3_backup_url,
                strict_layout=self.strict_layout,
            )
            self.node_logger.info(
                "Indexed %s: %d run group(s). %s",
                self.s3_backup_url,
                len(self._index),
                summarize(self._index),
            )
        return self._index

    def groups(self) -> list[BackupGroup]:
        """Return the run groups this run will process.

        Sorted by name when the whole backup is taken, and in the caller's own order
        when ``group`` named them -- an operator who listed the edges to redo gets
        them back in that order.

        ``group`` selects, ``exclude_groups`` then removes -- in that order, so a
        sweep can be resumed with ``--exclude-group`` for the edges already done
        without having to enumerate the ones that remain.

        Returns
        -------
        list[BackupGroup]

        Raises
        ------
        KeyError
            From :meth:`~amberscope.rerun.index.BackupIndex.group_for`, for a name
            that is not in the backup.
        FileNotFoundError
            When the backup holds no run group at all, or when the exclusions
            removed every one of them.
        """
        index = self.index()
        if self.group is not None:
            # `dict.fromkeys` de-duplicates while keeping the caller's order, so a
            # repeated `--group` does not plan (and publish) the same unit twice.
            selected = [index.group_for(name) for name in dict.fromkeys(self.group)]
        else:
            selected = sorted(index.groups.values(), key=lambda g: g.name)
            if not selected:
                raise FileNotFoundError(
                    f"No backup run groups found under {self.s3_backup_url}. "
                    "Expected at least one '<sysname>-<hash>-<date>/' directory."
                )

        if self.exclude_groups:
            kept = [group for group in selected if group.name not in self.exclude_groups]
            if not kept:
                raise FileNotFoundError(
                    f"Every selected run group under {self.s3_backup_url} was excluded. "
                    f"Excluded: {', '.join(sorted(self.exclude_groups))}. "
                    f"Selected before exclusion: {', '.join(group.name for group in selected)}."
                )
            selected = kept
        return selected

    # -- stage 2: plan ----------------------------------------------------

    def plan(self) -> dict[str, DownloadPlan]:
        """Build one explicit :class:`DownloadPlan` per ``(run group, partition)``.

        Both ligand-scoping guards run here, per group, **before** the group's
        download plan is built.  The placement is load-bearing: ``run()`` returns
        ``_dry_run_result`` straight after ``plan()`` when ``dry_run`` is set, so a
        guard living in ``_analyze_one`` or ``ScopeRerunFlow.__init__`` could never
        fire on ``--dry-run`` -- the one command a user runs to check an invocation
        before paying for it.  Here they fire on a dry run *and* before a single byte
        moves.  The same argument applies to the leg partitioning and to the
        aggregate byte cap, which is why both also live here.

        Returns
        -------
        dict[str, DownloadPlan]
            Keyed by :attr:`RerunUnit.key`, which *is* the group name whenever the
            group was not split.

        Raises
        ------
        FileNotFoundError
            When a run group has no node directory matching the selection.
        ValueError
            When the ligand list does not fit the selected legs (``auto_legs=False``),
            when an edge would be analysed with no ligand selections at all, or when
            a split group would publish its partitions on top of each other.
        RerunTooLargeError
            When the planned total exceeds ``max_total_bytes``.
        """
        if self._plans is not None:
            return self._plans

        index = self.index()
        roles = roles_for(need_trajectories=self.need_trajectories, need_restarts=self.need_restarts)
        plans: dict[str, DownloadPlan] = {}
        units: list[RerunUnit] = []
        for group in self.groups():
            nodes = group.select(trials=self.trials, legs=self.legs, roles=roles)
            if not nodes:
                raise FileNotFoundError(
                    f"Run group '{group.name}' has no node directory matching the selection "
                    f"(trials={self.trials}, legs={self.legs}, roles={roles}). "
                    f"Available: {group.trials}."
                )
            for unit in self._units_for(group, nodes):
                plan = build_download_plan(
                    _nodes_for_partition(nodes, unit.partition),
                    index=index,
                    dest_root=trials_root_for(self.output_root, group.group, unit.subdir),
                )
                self.node_logger.info("Run group %s: %s", unit.key, plan.describe())
                plans[unit.key] = plan
                units.append(unit)

        self._check_total_bytes(plans)
        self._units = units
        self._plans = plans
        return plans

    def units(self) -> list[RerunUnit]:
        """Return the ``(run group, leg partition)`` units this run will process.

        Planning is what discovers them -- the partitioning depends on which legs
        the selection actually matched -- so this triggers :meth:`plan`.

        Returns
        -------
        list[RerunUnit]
            In group-name order, each group's partitions in dual-topology,
            ``binder_src``, ``binder_dst`` order.
        """
        self.plan()
        assert self._units is not None  # `plan()` always sets it
        return self._units

    def _units_for(self, group: BackupGroup, nodes: Sequence[BackupNode]) -> list[RerunUnit]:
        """Guard one run group's ligand scope, then split it into units.

        The legs come from the *selected* node directories rather than from
        ``group.trials``, so ``--leg complex`` narrows what the guards and the
        partitioner see exactly as it narrows what the run analyses.

        Parameters
        ----------
        group : BackupGroup
            The run group about to be planned.
        nodes : Sequence[BackupNode]
            The node directories ``group.select`` returned.

        Returns
        -------
        list[RerunUnit]
        """
        legs = {node.key.leg for node in nodes if node.key is not None}
        self._check_ligand_scope(group, legs)

        partitions = partition_legs_for_ligands(legs, self.ligands)
        split = len(partitions) > 1
        if split:
            self._check_partition_destination(group, partitions)
            self.node_logger.info(
                "Run group %s: %d ligand-coherent leg partition(s) -- %s. Each gets its own "
                "pipeline, staging tree and analysis sub-prefix.",
                group.name,
                len(partitions),
                "; ".join(
                    f"{'+'.join(part.legs)} -> {', '.join(ligand.label for ligand in part.ligands) or '<no ligand>'}"
                    for part in partitions
                ),
            )
        return [RerunUnit(group=group, partition=partition, split=split) for partition in partitions]

    def _check_ligand_scope(self, group: BackupGroup, legs: Iterable[str]) -> None:
        """Run the ligand guards for one run group, before anything is downloaded.

        Guard A (:func:`~amberscope.rerun.ligands.check_leg_ligand_scope`) only fires
        when ``auto_legs`` is off; with it on, the same condition forks into
        :func:`~amberscope.rerun.ligands.partition_legs_for_ligands` instead.  Guard B
        (:func:`~amberscope.rerun.ligands.check_edge_ligands`) is unconditional and
        sees the *whole* leg selection: it refuses an edge analysed with no ligands
        at all, and there is nothing to partition when there are no ligands.

        Parameters
        ----------
        group : BackupGroup
        legs : Iterable[str]
            The legs the selected node directories cover.
        """
        if not self.auto_legs:
            check_leg_ligand_scope(legs, self.ligands)
        check_edge_ligands(
            sysname=group.sysname,
            legs=legs,
            spec=self.spec,
            ligands=self.ligands,
            allow_pooled_ligands=self.allow_pooled_ligands,
        )

    def _check_partition_destination(self, group: BackupGroup, partitions: Sequence[LegPartition]) -> None:
        """Refuse a split run group that would publish its partitions on top of itself.

        ``rerun_subprefix=None`` is the documented opt-out from the ``rerun/``
        sub-prefix, and it is exactly what makes the per-partition suffix vanish --
        at which point all the partitions share one prefix and, since
        ``scope_trial_collect`` / ``scope_trial_report`` carry no leg component,
        overwrite each other.  Silent in the absence of a destination: with no
        ``s3_analysis_url`` the sub-prefix is never composed at all.
        """
        if self.s3_analysis_url is None or self.rerun_subprefix:
            return
        labels = ", ".join(part.suffix.lstrip("_") or DUAL_TOPOLOGY_DIRNAME for part in partitions)
        raise ValueError(
            f"Run group '{group.name}' splits into {len(partitions)} ligand-coherent leg "
            f"partitions ({labels}), but the rerun sub-prefix was disabled. Every partition "
            "publishes the same 'scope_trial_collect' / 'scope_trial_report' node ids -- they "
            "carry no leg component -- so with one shared prefix they would overwrite each "
            "other, and `S3Mover.upload` is mode='sync', delete=False, so the survivors would "
            "still look like one coherent result.\n"
            "Either:\n"
            "  * drop --no-rerun-subprefix: the base ('rerun') gains each partition's suffix, "
            "giving rerun/, rerun_binder_src/ and rerun_binder_dst/; or\n"
            "  * restrict this invocation to a single leg with --leg, which leaves nothing to "
            "partition."
        )

    def _check_total_bytes(self, plans: Mapping[str, DownloadPlan]) -> None:
        """Log the planned aggregate, and abort when it exceeds the budget.

        Aggregate rather than per-unit: a per-unit cap on a 72-unit sweep passes 72
        times and still downloads the whole backup.
        """
        total = sum(plan.total_bytes for plan in plans.values())
        objects = sum(len(plan) for plan in plans.values())
        self.node_logger.info(
            "Planned %d group/partition unit(s): %d object(s), %s.",
            len(plans),
            objects,
            human_bytes(total),
        )
        if self.max_total_bytes is None or total <= self.max_total_bytes:
            return
        raise RerunTooLargeError(
            f"This invocation would download {human_bytes(total)} ({total} bytes) in "
            f"{objects} object(s) across {len(plans)} group/partition unit(s), which is more "
            f"than the {human_bytes(self.max_total_bytes)} budget "
            f"(--max-total-bytes {self.max_total_bytes}).\n"
            "A whole-campaign sweep with the default analysis preset is essentially the entire "
            "backup, so the total is checked here -- before the first byte moves, and on "
            "--dry-run too.\n"
            "Either raise the budget (--max-total-bytes, or 0 for no cap), or narrow the sweep:\n"
            "  * --group / --exclude-group  select run groups;\n"
            "  * --leg                      selects legs.\n"
            "--no-trajectories is deliberately NOT suggested here: it does shrink the download, but "
            "staging then fails anyway because TrialPayload.is_complete requires a trajectory, so "
            "the run dies after paying the download cost. See the xfail regression test "
            "`test_a_rem_only_run_should_fetch_without_a_trajectory_but_currently_cannot`."
        )

    # -- stage 3: fetch ---------------------------------------------------

    def fetch(self) -> dict[str, StagedRun]:
        """Execute every plan and stage each unit as its own pipeline tree.

        Stages without reaping, whatever ``keep_local`` says: its contract is to
        return a live :class:`~amberscope.rerun.stage.StagedRun` per unit, and a
        reaped one would point at a deleted tree.  So this is the one path on which
        the whole sweep lands on disk at once -- :meth:`analyze` is what a
        disk-bounded run goes through.

        Returns
        -------
        dict[str, StagedRun]
            Keyed by :attr:`RerunUnit.key`.  Already-staged units are returned from
            the cache rather than downloaded again.
        """
        plans = self.plan()
        for unit in self.units():
            self._fetch_one(unit, plans[unit.key])
        return self._staged

    def _fetch_one(self, unit: RerunUnit, plan: DownloadPlan) -> StagedRun:
        """Download and stage one unit, memoized on :attr:`RerunUnit.key`.

        Called per unit from :meth:`analyze` rather than through :meth:`fetch`, so a
        sweep interleaves fetching and analysing instead of pulling every byte of
        every group up front.

        Parameters
        ----------
        unit : RerunUnit
        plan : DownloadPlan
            ``self.plan()[unit.key]``, passed in so the caller's lookup is not
            repeated.

        Returns
        -------
        StagedRun
        """
        cached = self._staged.get(unit.key)
        if cached is not None:
            return cached

        run_download_plan(plan, self._mover(), node_logger=self.node_logger)
        staged_run = stage_run_group(
            unit.group,
            stage_root=self.output_root,
            subdir=unit.subdir,
            flow_name=unit.group.resolve_flow_name(self.flow_name),
            trials=self._staged_pairs(unit),
            target=self.target,
            strict_trials=self.strict_trials,
        )
        self._validate_states(staged_run)
        self._staged[unit.key] = staged_run
        return staged_run

    def _staged_pairs(self, unit: RerunUnit) -> Optional[list[tuple[int, str]]]:
        """Return the ``(trial, leg)`` pairs to stage, or ``None`` for "all of them".

        ``None`` is not the same as the full list to
        :func:`~amberscope.rerun.stage.stage_run_group`, which reads
        ``trials is not None`` to decide whether it was given a restriction -- so the
        unrestricted case keeps taking the branch it always took.
        """
        if self.trials is None and self.legs is None and not unit.split:
            return None
        return self._wanted_pairs(unit.group, legs=unit.partition.legs if unit.split else None)

    def _wanted_pairs(self, group: BackupGroup, *, legs: Optional[Sequence[str]] = None) -> list[tuple[int, str]]:
        """Return the ``(trial, leg)`` pairs left after the trial/leg filters.

        Parameters
        ----------
        group : BackupGroup
        legs : Sequence[str], optional
            Overrides ``self.legs``.  A partitioned unit passes its own legs, which
            are already a subset of ``self.legs`` -- the partitioner is fed the legs
            ``group.select`` returned, and those have been filtered already.
        """
        wanted_legs = self.legs if legs is None else list(legs)
        pairs = group.trials
        if self.trials is not None:
            pairs = [pair for pair in pairs if pair[0] in set(self.trials)]
        if wanted_legs is not None:
            pairs = [pair for pair in pairs if pair[1] in set(wanted_legs)]
        return pairs

    def _validate_states(self, staged: StagedRun) -> None:
        """Reject a requested window no staged trial can resolve, before launching."""
        for trial in staged.trials:
            validate_states(
                self.states,
                trial.payload.trajectory_lambdas,
                where=f"{staged.group.name} {trial.node_id}",
            )

    # -- stage 4: analyze -------------------------------------------------

    def analyze(self) -> list[RerunResult]:
        """Stage, launch and reap one pipeline per ``(run group, leg partition)`` unit.

        Fetching happens per unit here rather than through :meth:`fetch`, so a
        90 GB sweep is not fully downloaded before the first analysis starts, and so
        a unit that fails to download is one failed unit rather than a dead sweep.
        The reap closes the same loop at the other end: without it, "not downloaded
        up front" only means the disk fills up in instalments.

        Returns
        -------
        list[RerunResult]
            One per **successful** unit, in unit order.  Failures, when
            ``keep_going`` is in effect, land on :attr:`failures` instead; a caller
            producing an exit code must check it, since an all-failed sweep still
            returns normally.  A unit whose uploader completed despite a failed
            analysis node counts as successful but carries the failures on
            :attr:`RerunResult.node_failures`; check that too.

        Raises
        ------
        Exception
            Whatever a unit raised, when ``keep_going`` resolves to ``False``.  That
            path deliberately does **not** reap: a fail-fast run is being debugged,
            and its staged tree is the evidence.
        """
        plans = self.plan()
        units = self.units()
        keep_going = self._should_keep_going(units)

        results: list[RerunResult] = []
        self.failures = []
        for unit in units:
            staged: Optional[StagedRun] = None
            try:
                staged = self._fetch_one(unit, plans[unit.key])
                result = self._analyze_one(unit, staged)
                self._reap_unit(unit, staged, result=result)
                results.append(result)
            except Exception as exc:
                if not keep_going:
                    raise
                # `exc_info` on purpose: the summary carries one line per failure, and
                # the traceback is the only way to tell a missing object from a broken
                # artifact map after a 72-unit sweep has finished.
                self.node_logger.error("Unit %s failed: %s: %s", unit.key, type(exc).__name__, exc, exc_info=True)
                self.failures.append(
                    RerunFailure(unit=unit.key, group_name=unit.group.name, error=f"{type(exc).__name__}: {exc}")
                )
                # The downloads still go, even here -- a 72-unit sweep in which every
                # failure keeps its payload is exactly the disk problem the reap exists
                # to solve. The analysis output stays for debugging.
                if staged is not None:
                    self._reap_unit(unit, staged, result=None)
        self._log_outcome(len(results), keep_going)
        return results

    def _should_keep_going(self, units: Sequence[RerunUnit]) -> bool:
        """Resolve the keep-going policy for a run over ``units``.

        ``None`` means "whatever fits this run": a sweep keeps going because one bad
        edge must not discard the others, while a run over a single edge raises where
        it broke, which is what a user debugging that edge wants.

        Counted over **run groups, not units**.  Auto-partitioning turns one CBFE edge
        into three units, so counting units would silently flip a deliberately narrowed
        ``--group <edge> --dual-topology`` into keep-going and swallow a failed leg into
        :attr:`failures` -- where a library caller that does not inspect it sees a normal
        return with a third of the analysis quietly missing.  The operator's unit of
        intent is the edge they asked for, so that is what decides.
        """
        if self.keep_going is not None:
            return self.keep_going
        return len({unit.group.name for unit in units}) > 1

    def _log_outcome(self, succeeded: int, keep_going: bool) -> None:
        """Log the per-unit summary a sweep ends with."""
        if not self.failures:
            if succeeded > 1:
                self.node_logger.info("All %d group/partition unit(s) completed.", succeeded)
            return
        listed = "\n".join(f"  - {failure.unit}: {failure.error}" for failure in self.failures)
        self.node_logger.error(
            "%d of %d group/partition unit(s) failed (keep_going=%s):\n%s",
            len(self.failures),
            succeeded + len(self.failures),
            keep_going,
            listed,
        )

    def _analyze_one(self, unit: RerunUnit, staged: StagedRun) -> RerunResult:
        """Run one staged unit end to end."""
        # Deferred so `amberscope.flows` can import `close_pipeline_loggers` from this
        # module without a cycle. `flows/__init__` also orders `.rerun` first, but this
        # is the guarantee.
        from amberscope.flows.rerun import ScopeRerunFlow, build_rerun_sources

        analysis_url = self._resolve_analysis_url(unit.partition.suffix)
        if analysis_url is not None:
            self._check_destination(staged, analysis_url)

        sources = build_rerun_sources(staged, target=self.target)
        flow = ScopeRerunFlow(
            self._pipeline_name(unit, staged),
            sources=sources,
            spec=self.spec,
            states=self.states,
            collect=self.collect,
            report=self.report,
            wnid_prefix=self.wnid_prefix,
            skippable=self.skippable,
            link_trajectory=self.link_trajectory,
            fails_system=self.fails_system,
            s3_analysis_url=analysis_url,
            s3_mover=self._s3_analysis_mover,
            s3_analysis_kwargs=self._analysis_kwargs(staged),
            # This partition's ligands, not the runner's: the whole point of the split
            # is that `binder_src` gets one of them. For an unsplit run the two are the
            # same object contents, so nothing about the existing graph moves.
            ligands=unit.partition.ligands,
        )

        result = RerunResult(
            group_name=staged.group.name,
            sysname=staged.sysname,
            unique_hash=staged.group.unique_hash,
            date_str=staged.group.date_str,
            flow_name=staged.flow_name,
            cwd=staged.cwd,
            node_ids=flow.uploading_node_ids(),
            analysis_url=analysis_url,
            trials=[(t.trial, t.leg) for t in staged.trials],
            skipped_trials=list(staged.skipped),
            partition_suffix=unit.partition.suffix,
            legs=list(unit.partition.legs),
        )

        if self.dry_run:
            self.node_logger.info(
                "[DRY RUN] %s would publish %d node director(ies) under %s",
                unit.key,
                len(result.node_ids),
                analysis_url or "<no destination>",
            )
            return result

        pipeline = self._build_pipeline(unit, staged, flow, result)
        run_error: Optional[PipelineRunError] = None
        try:
            pipeline.launch()
        except PipelineRunError as exc:
            # Raised after the whole DAG ran, for a failed `fails_system=True` node (the
            # staging nodes). Analysis failures alone do not raise; both are judged below.
            run_error = exc
        finally:
            # Per unit, not per sweep. FD growth is per *node run*, and a 72-pipeline
            # sweep is exactly where an un-closed handler per node exhausts the limit.
            close_pipeline_loggers(pipeline)
        result.launched = True
        result.uploader_completed = self._uploader_completed(pipeline, flow)
        # amberstudio raises only for a failed `fails_system=True` node; every analysis node
        # here is `fails_system=False`, so the ledger, not the raise, says whether any failed.
        result.node_failures = _describe_failures(pipeline)
        if run_error is None and not result.node_failures:
            return result

        if flow.s3_analysis_node is not None and not result.uploader_completed:
            # The unit's deliverable is what its uploader publishes; it did not run to
            # completion, so nothing it published can be trusted: the unit failed.
            if run_error is None:
                run_error = PipelineRunError(
                    f"Unit {unit.key}: the analysis uploader did not complete; worknode failures:\n"
                    + "\n".join(f"  - {line}" for line in result.node_failures)
                )
            raise run_error
        # Either the uploader completed, or there is none and the analysis output stays
        # local anyway: whatever the surviving nodes produced is the unit's (partial) result.
        self.node_logger.error(
            "Unit %s produced a partial analysis: %d worknode failure(s) were recorded%s.\n%s",
            unit.key,
            len(result.node_failures),
            ", but its uploader completed" if result.uploader_completed else "",
            "\n".join(f"  - {line}" for line in result.node_failures),
        )
        return result

    @staticmethod
    def _uploader_completed(pipeline: Pipeline, flow: Any) -> bool:
        """Whether ``flow``'s analysis uploader ended ``COMPLETED`` in ``pipeline``.

        Read from the pipeline's node map rather than the flow's own node object,
        because a pipeline resumed from a checkpoint runs its checkpointed copy.
        ``False`` when the flow has no uploader (no ``s3_analysis_url``).
        """
        node = flow.s3_analysis_node
        if node is None:
            return False
        live = pipeline.get_node_map().get(node.id, node)
        return live.status == WorkNodeStatus.COMPLETED

    def _pipeline_name(self, unit: RerunUnit, staged: StagedRun) -> str:
        """Name the pipeline (and its flow) after the unit, not just the system.

        The suffix is empty for an unsplit run, so this is the name it always had.
        It is legibility only: ``ScopeRerunFlow``'s name reaches no work node id, so
        it cannot change the published key set.
        """
        return f"scopererun_{staged.sysname}{unit.partition.suffix}"

    def _build_pipeline(self, unit: RerunUnit, staged: StagedRun, flow: Any, result: RerunResult) -> Pipeline:
        """Construct the pipeline and override its captured script before wiring."""
        pipeline = Pipeline(
            self._pipeline_name(unit, staged),
            cwd=staged.cwd,
            scheduler=ReferenceScheduler(
                max_cores=self.analysis_max_cores,
                max_gpus=0,
                allow_gpu_oversubscription=True,
            ),
            ignore_checkpoint=self.ignore_checkpoint,
            validate_checkpoint=self.validate_checkpoint,
            only_systems={staged.sysname},
        )

        # `Pipeline.__init__` already ran `_capture_creation_script`, and
        # `infer_invocation_script` excludes only frames under *amberstudio's* root --
        # so without this override the uploaded "invocation script" would be an
        # amberscope source file. `_setup_new_node` pushes these onto every node with
        # `accepts_creation_script` at append time, so they must be set BEFORE
        # `append_flow`.
        pipeline.creation_script_path = None
        pipeline.creation_script_name = SCRIPT_OBJECT_NAME
        pipeline.creation_script_text = build_creation_script(
            source_url=self.s3_backup_url,
            group_name=staged.group.name,
            sysname=staged.sysname,
            unique_hash=staged.group.unique_hash,
            date_str=staged.group.date_str,
            flow_name=staged.flow_name,
            node_ids=result.node_ids,
            argv=self.argv,
        )

        pipeline.append_flow(flow)
        return pipeline

    # -- overwrite safety -------------------------------------------------

    def _resolve_analysis_url(self, partition_suffix: str = "") -> Optional[str]:
        """Return the composed destination URL, sub-prefix included.

        ``rerun_subprefix`` is the **base**; a partition appends its own suffix to
        it, so one sweep publishes under ``rerun/``, ``rerun_binder_src/`` and
        ``rerun_binder_dst/``.  An unsplit run passes the empty suffix and lands
        exactly where it did before.
        """
        if self.s3_analysis_url is None:
            return None
        subprefix = f"{self.rerun_subprefix}{partition_suffix}" if self.rerun_subprefix else self.rerun_subprefix
        return compose_analysis_url(self.s3_analysis_url, subprefix)

    def _analysis_kwargs(self, staged: StagedRun) -> dict[str, Any]:
        """Build the pinned-identity kwargs forwarded to the uploader.

        ``unique_hash`` is passed as the 8-character hex **string** it was parsed as.
        ``BaseS3Backup``'s ``Optional[int]`` annotation is wrong at the source -- the
        value it generates is ``uuid4().hex[:8]`` and it is only ever formatted into an
        f-string -- and it is not amberscope's to fix.
        """
        kwargs: dict[str, Any] = {
            "node_cls": ScopeRerunS3AnalysisBackup,
            "unique_hash": staged.group.unique_hash,
            "date_str": staged.group.date_str,
        }
        if S3Config is not None:
            kwargs["s3_config"] = S3Config(metadata=self.object_metadata(staged))
        return kwargs

    def object_metadata(self, staged: StagedRun) -> dict[str, str]:
        """Return the S3 object metadata every uploaded object carries.

        The third overwrite layer.  ``S3Config(metadata=...)`` is plumbed all the way
        to ``extra_args["Metadata"]``, so this is invisible to a key-grammar reader and
        free to ``HEAD``.

        Parameters
        ----------
        staged : StagedRun

        Returns
        -------
        dict[str, str]
        """
        return {
            "amberscope-rerun": "1",
            "amberscope-rerun-source": self.s3_backup_url,
            "amberscope-rerun-group": staged.group.name,
            "amberscope-rerun-executed-at": datetime.now(timezone.utc).strftime("%Y-%m-%d"),
            "amberscope-rerun-flow-name": staged.flow_name.name,
            "amberscope-rerun-flow-name-source": staged.flow_name.source,
        }

    def _check_destination(self, staged: StagedRun, analysis_url: str) -> None:
        """Abort when the composed group prefix already holds objects.

        Runs at the **runner** level rather than through ``_try_and_skip``, which is
        hardcoded ``False`` and would fire inside ``_run`` -- after the analysis has
        already been computed.
        """
        if self.allow_overwrite:
            self.node_logger.warning(
                "allow_overwrite=True: existing objects under %s/%s will be overwritten or merged into.",
                analysis_url,
                staged.group.name,
            )
            return

        existing = self._existing_keys(analysis_url, staged.group.name)
        if not existing:
            return
        listed = "\n".join(f"  - {key}" for key in existing[:10])
        more = f"\n  ... and {len(existing) - 10} more" if len(existing) > 10 else ""
        raise RerunDestinationExistsError(
            f"{analysis_url}/{staged.group.name}/ already holds {len(existing)} object(s):\n{listed}{more}\n\n"
            "A rerun pins sysname, hash AND date, so it would PUT over these at identical keys -- and "
            "`S3Mover.upload` is mode='sync', delete=False, so anything it does not reproduce would "
            "survive alongside and still look like part of one coherent result.\n"
            "Publish elsewhere (--s3-analysis-url), keep the default 'rerun/' sub-prefix, or pass "
            "--allow-overwrite if replacing them is what you mean."
        )

    def _existing_keys(self, analysis_url: str, group_name: str) -> list[str]:
        """List the keys already present under the composed group prefix."""
        parsed = S3URL.parse(analysis_url) if S3URL is not None else None
        if parsed is None:  # pragma: no cover - needs boto3 absent AND a URL given
            return []
        prefix = "/".join(filter(None, (parsed.key.rstrip("/"), group_name))) + "/"
        paginator = self._analysis_client().get_paginator("list_objects_v2")
        keys: list[str] = []
        for page in paginator.paginate(Bucket=parsed.bucket, Prefix=prefix):
            for entry in page.get("Contents", ()):
                key = entry["Key"]
                if not key.endswith("/"):
                    keys.append(key)
        return sorted(keys)

    # -- local disk -------------------------------------------------------

    def unpublished_node_ids(self, result: RerunResult) -> list[str]:
        """Return the ids of ``result`` that are **not** present at the destination.

        ``BaseS3Backup`` names each uploading node's directory
        ``f"{node_id}-{sysname}-{hash}-{date}"`` (``_build_backup_name``), and its
        trailing three components are exactly :attr:`RerunResult.group_name`.  So one
        listing of the composed group prefix answers the question for every node at
        once.

        This is the second post-condition that gates the reap, after the uploader's
        own ``COMPLETED`` status (:attr:`RerunResult.uploader_completed`).  The status
        alone is not enough: every analysis node runs with ``fails_system=False``, so
        one that failed leaves the uploader to complete with that node's directory
        missing.

        Parameters
        ----------
        result : RerunResult

        Returns
        -------
        list[str]
            Sorted.  Empty means every node's directory was found -- and therefore
            that the analysis output is safe to delete locally.

        Notes
        -----
        With ``allow_overwrite=True`` this degrades to a presence check: the
        pre-flight guard has already been told that objects may be there, so a
        directory found here could be a survivor of the run being overwritten rather
        than something this invocation wrote.  Distinguishing them would mean
        snapshotting the prefix before the launch and comparing ``LastModified``,
        which buys nothing an operator who passed ``--allow-overwrite`` has not
        already accepted.
        """
        if result.analysis_url is None or not result.node_ids:
            return sorted(result.node_ids)
        keys = self._existing_keys(result.analysis_url, result.group_name)
        return sorted(
            node_id for node_id in result.node_ids if not any(f"/{node_id}-{result.group_name}/" in key for key in keys)
        )

    def _reap_unit(self, unit: RerunUnit, staged: StagedRun, *, result: Optional[RerunResult]) -> None:
        """Take one unit's staged tree back off local disk.

        Downloads always go; the analysis output goes only once it has been seen at
        the destination.  See the module docstring for why the two halves differ, and
        :meth:`unpublished_node_ids` for what "seen" means.

        Parameters
        ----------
        unit : RerunUnit
            Only its :attr:`~RerunUnit.key`, to evict the staging cache.
        staged : StagedRun
            Supplies both paths that get removed: :attr:`~StagedRun.trials_root` and
            :attr:`~StagedRun.cwd`.
        result : RerunResult or None
            ``None`` for a unit that raised.  Reaps the downloads and keeps the rest.
            Otherwise stamped in place with what was done.
        """
        if self.keep_local:
            self.node_logger.info("keep_local=True: leaving %s in place.", staged.cwd)
            return

        # Evicted whatever happens next. A `StagedRun` whose `__trials__` is gone
        # cannot be handed to `stage_run_group` or `ScopeRerunSource` again, so keeping
        # it reachable through `self._staged` only offers a caller a broken handle.
        self._staged.pop(unit.key, None)

        if result is None:
            freed = reap_tree(staged.trials_root, node_logger=self.node_logger)
            self.node_logger.info(
                "Unit %s failed: freed %s of downloads, keeping its analysis output in %s.",
                unit.key,
                human_bytes(freed),
                staged.cwd,
            )
            return

        if result.analysis_url is None:
            result.freed_bytes = reap_tree(staged.trials_root, node_logger=self.node_logger)
            self.node_logger.info(
                "Unit %s published nowhere (no s3_analysis_url): freed %s of downloads and kept its "
                "analysis output in %s, which is the only copy of it.",
                unit.key,
                human_bytes(result.freed_bytes),
                staged.cwd,
            )
            return

        if not result.uploader_completed:
            result.freed_bytes = reap_tree(staged.trials_root, node_logger=self.node_logger)
            self.node_logger.error(
                "Unit %s: its analysis uploader did not complete, so its analysis output stays in %s. "
                "Freed %s of downloads.",
                unit.key,
                staged.cwd,
                human_bytes(result.freed_bytes),
            )
            return

        missing = self.unpublished_node_ids(result)
        if missing:
            result.freed_bytes = reap_tree(staged.trials_root, node_logger=self.node_logger)
            self.node_logger.error(
                "Unit %s is missing %d of %d node director(ies) under %s/%s, so its analysis output "
                "stays in %s: %s.\n"
                "Its uploader completed, so a node upstream of it failed (fails_system is False) or "
                "the upload was partial; the destination listing is what catches this. Freed %s of "
                "downloads.",
                unit.key,
                len(missing),
                len(result.node_ids),
                result.analysis_url,
                result.group_name,
                staged.cwd,
                ", ".join(missing),
                human_bytes(result.freed_bytes),
            )
            return

        result.published_verified = True
        result.freed_bytes = reap_tree(staged.cwd, node_logger=self.node_logger)
        result.local_removed = True
        pruned = prune_empty_parents(staged.cwd.parent, stop=self.output_root, node_logger=self.node_logger)
        self.node_logger.info(
            "Unit %s: all %d node director(ies) verified under %s/%s; removed %s, freeing %s%s.",
            unit.key,
            len(result.node_ids),
            result.analysis_url,
            result.group_name,
            staged.cwd,
            human_bytes(result.freed_bytes),
            f" and pruning {pruned} empty parent director(ies)" if pruned else "",
        )

    # -- the whole thing --------------------------------------------------

    def run(self) -> list[RerunResult]:
        """Index, plan, fetch and analyse every selected unit.

        Returns
        -------
        list[RerunResult]
            One per ``(run group, leg partition)`` unit.  A ``dry_run`` returns
            results with ``launched=False`` and downloads nothing; a keep-going
            sweep returns only the units that succeeded, with the rest on
            :attr:`failures`.
        """
        self.index()
        plans = self.plan()
        if self.dry_run:
            return [self._dry_run_result(unit, plans[unit.key]) for unit in self.units()]
        return self.analyze()

    def _dry_run_result(self, unit: RerunUnit, plan: DownloadPlan) -> RerunResult:
        """Report what a unit would fetch and publish, without touching anything."""
        group = unit.group
        resolved_flow = group.resolve_flow_name(self.flow_name)
        analysis_url = self._resolve_analysis_url(unit.partition.suffix)
        self.node_logger.info(
            "[DRY RUN] %s: %s; legs %s; flow name %r (from %s); destination %s",
            unit.key,
            plan.describe(),
            ", ".join(unit.partition.legs) or "<none>",
            resolved_flow.name,
            resolved_flow.source,
            analysis_url or "<none>",
        )
        return RerunResult(
            group_name=group.name,
            sysname=group.sysname,
            unique_hash=group.group.unique_hash,
            date_str=group.group.date_str,
            flow_name=resolved_flow,
            cwd=run_group_cwd(self.output_root, group.group, unit.subdir),
            node_ids=[],
            analysis_url=analysis_url,
            trials=self._wanted_pairs(group, legs=unit.partition.legs if unit.split else None),
            launched=False,
            partition_suffix=unit.partition.suffix,
            legs=list(unit.partition.legs),
        )
