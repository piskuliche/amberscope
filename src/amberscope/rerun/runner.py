"""Drive a whole re-analysis: index -> plan -> fetch -> analyze -> publish.

The four stages are separately callable and individually cached, because they fail
for entirely different reasons and a user debugging one should not have to pay for
the others.  :meth:`S3BackupAnalysisRunner.run` is just the four in order.

Overwrite safety
----------------

Pinning ``sysname``, ``hash`` *and* ``date`` is what makes a rerun's output
indistinguishable from a live run's -- and is also exactly what makes it able to
overwrite one.  ``BaseS3Backup._try_and_skip`` is hardcoded ``False`` and
``S3Mover.upload`` defaults to ``mode="sync", delete=False``, so a rerun PUTs over
live objects at identical keys **and** leaves behind any stale original it does not
reproduce: a silently merged directory, which is worse than a clean overwrite
because it still looks complete.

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
"""

from __future__ import annotations

import logging
import shlex
from dataclasses import dataclass, field
from datetime import datetime, timezone
from logging import Logger
from pathlib import Path
from typing import Any, Iterable, Optional, Sequence, Union

from amberstudio import Pipeline
from amberstudio.primitives import build_version_comment
from amberstudio.schedulers import ReferenceScheduler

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
from .ligands import check_edge_ligands, check_leg_ligand_scope
from .stage import StagedRun, stage_run_group, trials_root_for

try:
    from amberstudio.execution import S3Config, S3Mover, S3URL
except ImportError:  # pragma: no cover - optional dependency
    S3Config = S3Mover = S3URL = None  # type: ignore[assignment,misc]

__all__ = (
    "DEFAULT_RERUN_SUBPREFIX",
    "HAS_S3_SUPPORT",
    "MISSING_S3_MSG",
    "RerunDestinationExistsError",
    "RerunResult",
    "S3BackupAnalysisRunner",
    "SCRIPT_OBJECT_NAME",
    "build_creation_script",
    "close_logger",
    "close_pipeline_loggers",
    "compose_analysis_url",
    "validate_states",
)

logger = logging.getLogger(__name__)

#: Whether the optional boto3/S3 stack is importable at all.
HAS_S3_SUPPORT: bool = S3Mover is not None

MISSING_S3_MSG = "scopererun requires boto3, which is not installed. Install it with: pip install amberscope[aws]"

#: Appended to ``--s3-analysis-url`` unless the caller opts out.  See layer 1 above.
DEFAULT_RERUN_SUBPREFIX = "rerun"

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


@dataclass
class RerunResult:
    """What one run group produced.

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
        The composed destination, including the ``rerun/`` sub-prefix.
    trials : list[tuple[int, str]]
        The ``(trial, leg)`` pairs analysed.
    skipped_trials : list[tuple[int, str]]
        Pairs dropped by ``strict_trials=False``.
    launched : bool
        ``False`` for a dry run.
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
    group : str, optional
        Restrict to one run group by name.  Default: every group found.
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
    analysis_max_cores : int, default 1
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
    ignore_checkpoint, validate_checkpoint : bool
        Forwarded to :class:`~amberstudio.pipeline.Pipeline`.
    dry_run : bool, default False
        Index, plan and report -- download nothing, launch nothing.
    argv : Sequence[str], optional
        Recorded in the captured script object.
    node_logger : logging.Logger, optional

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
        group: Optional[str] = None,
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
        analysis_max_cores: int = 1,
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
        self.group = group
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
        self.ignore_checkpoint = ignore_checkpoint
        self.validate_checkpoint = validate_checkpoint
        self.dry_run = dry_run
        self.argv = list(argv) if argv is not None else []
        self.node_logger = node_logger if node_logger is not None else logger

        self._s3_client = s3_client
        self._s3_mover = s3_mover
        self._s3_analysis_mover = s3_analysis_mover
        self._index: Optional[BackupIndex] = None
        self._plans: Optional[dict[str, DownloadPlan]] = None
        self._staged: Optional[dict[str, StagedRun]] = None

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
        """Return the run groups this run will process, sorted by name."""
        index = self.index()
        if self.group is not None:
            return [index.group_for(self.group)]
        selected = sorted(index.groups.values(), key=lambda g: g.name)
        if not selected:
            raise FileNotFoundError(
                f"No backup run groups found under {self.s3_backup_url}. "
                "Expected at least one '<sysname>-<hash>-<date>/' directory."
            )
        return selected

    # -- stage 2: plan ----------------------------------------------------

    def plan(self) -> dict[str, DownloadPlan]:
        """Build one explicit :class:`DownloadPlan` per run group.

        Both ligand-scoping guards run here, per group, **before** the group's
        download plan is built.  The placement is load-bearing: ``run()`` returns
        ``_dry_run_result`` straight after ``plan()`` when ``dry_run`` is set, so a
        guard living in ``_analyze_one`` or ``ScopeRerunFlow.__init__`` could never
        fire on ``--dry-run`` -- the one command a user runs to check an invocation
        before paying for it.  Here they fire on a dry run *and* before a single byte
        moves.

        Returns
        -------
        dict[str, DownloadPlan]
            Keyed by group name.

        Raises
        ------
        FileNotFoundError
            When a run group has no node directory matching the selection.
        ValueError
            When the ligand list does not fit the selected legs, or an edge would be
            analysed with no ligand selections at all.
        """
        if self._plans is not None:
            return self._plans

        index = self.index()
        roles = roles_for(need_trajectories=self.need_trajectories, need_restarts=self.need_restarts)
        plans: dict[str, DownloadPlan] = {}
        for group in self.groups():
            nodes = group.select(trials=self.trials, legs=self.legs, roles=roles)
            if not nodes:
                raise FileNotFoundError(
                    f"Run group '{group.name}' has no node directory matching the selection "
                    f"(trials={self.trials}, legs={self.legs}, roles={roles}). "
                    f"Available: {group.trials}."
                )
            self._check_ligand_scope(group, nodes)
            plan = build_download_plan(
                nodes,
                index=index,
                dest_root=trials_root_for(self.output_root, group.group),
            )
            self.node_logger.info("Run group %s: %s", group.name, plan.describe())
            plans[group.name] = plan
        self._plans = plans
        return plans

    def _check_ligand_scope(self, group: BackupGroup, nodes: Sequence[BackupNode]) -> None:
        """Run both ligand guards for one run group, before anything is downloaded.

        The legs come from the *selected* node directories rather than from
        ``group.trials``, so ``--leg complex`` narrows what the guards see exactly as
        it narrows what the run analyses.

        Parameters
        ----------
        group : BackupGroup
            The run group about to be planned.
        nodes : Sequence[BackupNode]
            The node directories ``group.select`` returned.
        """
        legs = {node.key.leg for node in nodes if node.key is not None}
        check_leg_ligand_scope(legs, self.ligands)
        check_edge_ligands(
            sysname=group.sysname,
            legs=legs,
            spec=self.spec,
            ligands=self.ligands,
            allow_pooled_ligands=self.allow_pooled_ligands,
        )

    # -- stage 3: fetch ---------------------------------------------------

    def fetch(self) -> dict[str, StagedRun]:
        """Execute every plan and stage each group as a pipeline tree.

        Returns
        -------
        dict[str, StagedRun]
            Keyed by group name.
        """
        if self._staged is not None:
            return self._staged

        plans = self.plan()
        staged: dict[str, StagedRun] = {}
        for group in self.groups():
            run_download_plan(plans[group.name], self._mover(), node_logger=self.node_logger)
            staged_run = stage_run_group(
                group,
                stage_root=self.output_root,
                flow_name=group.resolve_flow_name(self.flow_name),
                trials=None if self.trials is None and self.legs is None else self._wanted_pairs(group),
                target=self.target,
                strict_trials=self.strict_trials,
            )
            self._validate_states(staged_run)
            staged[group.name] = staged_run
        self._staged = staged
        return staged

    def _wanted_pairs(self, group: BackupGroup) -> list[tuple[int, str]]:
        """Return the ``(trial, leg)`` pairs left after the trial/leg filters."""
        pairs = group.trials
        if self.trials is not None:
            pairs = [pair for pair in pairs if pair[0] in set(self.trials)]
        if self.legs is not None:
            pairs = [pair for pair in pairs if pair[1] in set(self.legs)]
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
        """Build and launch one pipeline per staged run group.

        Returns
        -------
        list[RerunResult]
            One per run group, in group-name order.
        """
        return [self._analyze_one(staged) for _group_name, staged in sorted(self.fetch().items())]

    def _analyze_one(self, staged: StagedRun) -> RerunResult:
        """Run one staged group end to end."""
        # Deferred so `amberscope.flows` can import `close_pipeline_loggers` from this
        # module without a cycle. `flows/__init__` also orders `.rerun` first, but this
        # is the guarantee.
        from amberscope.flows.rerun import ScopeRerunFlow, build_rerun_sources

        analysis_url = self._resolve_analysis_url()
        if analysis_url is not None:
            self._check_destination(staged, analysis_url)

        sources = build_rerun_sources(staged, target=self.target)
        flow = ScopeRerunFlow(
            f"scopererun_{staged.sysname}",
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
            ligands=self.ligands,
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
        )

        if self.dry_run:
            self.node_logger.info(
                "[DRY RUN] %s would publish %d node director(ies) under %s",
                staged.group.name,
                len(result.node_ids),
                analysis_url or "<no destination>",
            )
            return result

        pipeline = self._build_pipeline(staged, flow, result)
        try:
            pipeline.launch()
        finally:
            close_pipeline_loggers(pipeline)
        result.launched = True
        return result

    def _build_pipeline(self, staged: StagedRun, flow: Any, result: RerunResult) -> Pipeline:
        """Construct the pipeline and override its captured script before wiring."""
        pipeline = Pipeline(
            f"scopererun_{staged.sysname}",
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

    def _resolve_analysis_url(self) -> Optional[str]:
        """Return the composed destination URL, sub-prefix included."""
        if self.s3_analysis_url is None:
            return None
        return compose_analysis_url(self.s3_analysis_url, self.rerun_subprefix)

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

    # -- the whole thing --------------------------------------------------

    def run(self) -> list[RerunResult]:
        """Index, plan, fetch and analyse every selected run group.

        Returns
        -------
        list[RerunResult]
            One per run group.  A ``dry_run`` returns results with
            ``launched=False`` and downloads nothing.
        """
        self.index()
        plans = self.plan()
        if self.dry_run:
            return [self._dry_run_result(group, plans[group.name]) for group in self.groups()]
        return self.analyze()

    def _dry_run_result(self, group: BackupGroup, plan: DownloadPlan) -> RerunResult:
        """Report what a run would fetch and publish, without touching anything."""
        resolved_flow = group.resolve_flow_name(self.flow_name)
        analysis_url = self._resolve_analysis_url()
        self.node_logger.info(
            "[DRY RUN] %s: %s; flow name %r (from %s); destination %s",
            group.name,
            plan.describe(),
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
            cwd=Path(self.output_root, group.name),
            node_ids=[],
            analysis_url=analysis_url,
            trials=self._wanted_pairs(group),
            launched=False,
        )
