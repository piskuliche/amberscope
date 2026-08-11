"""Re-emit one archived alchemical trial as if a ``LambdaMDRun`` had just produced it.

``inject_analysis`` attaches its analysis subgraph to *nodes*, and every downstream
consumer reads provenance off the node instance
(``amberscope.injection.selectors._describe`` reads ``trial`` / ``stage`` / ``reverse``;
``exchange_trials`` reads ``exchange``).  So re-analyzing a backup needs a node that
stands where the original ``LambdaMDRun`` stood and emits what it emitted:

* ``BaseTopologyFile``
* ``BaseTrajectoryStatesFile`` -- the endpoint windows, which is all a backup holds
* ``BaseStructureReferenceFile``, ``BaseRestartStatesFile``, ``BaseMdoutStates`` and
  ``Remlog``, when the backup carried them

Two design points are load-bearing.

**The work node id is reconstructed, not invented.**  All six production flows name
their production trial ``f"t{trial}_{leg}_{flowname}"``, and ``inject_analysis``
builds analysis ids as ``f"{wnid_prefix}_{factory}_{target_node.node.id}"``.  Feeding
this node the reconstructed id is what makes a rerun's uploaded S3 key set equal to
what a live run over the same data would have produced.  See
:func:`amberscope.rerun.keys.md_node_id`.

**The remlog must arrive decompressed.**  ``Remlog`` inherits ``_check_file``, which
compares ``filepath.suffix``, and ``Path("remd_x.log.tar.zst").suffix`` is ``".zst"``.
:func:`amberscope.rerun.stage.collect_trial_payload` unwraps the single-file archives
before this node ever sees them.

Non-endpoint lambda windows are **not** in a backup, by design -- ``S3Backup`` never
received them.  So a rerun's ``ScopeStateSlice(state="first")`` and
``state="last"`` resolve exactly as they did live, while an explicit intermediate
lambda raises.  That is an accepted limitation, not a bug to route around.
"""

from __future__ import annotations

import logging
import os
import shutil
from pathlib import Path
from typing import Any

from amberstudio.artifacts import (
    ArtifactContainer,
    BaseArtifact,
    BaseMdoutStates,
    BaseRestartStatesFile,
    BaseStructureReferenceFile,
    BaseTopologyFile,
    BaseTrajectoryStatesFile,
    Remlog,
)
from amberstudio.primitives import dirpath_t
from amberstudio.worknodes import BaseSingleWorkNode, worknodehelper

from amberscope.rerun.stage import (
    KIND_MDOUT,
    KIND_REFERENCE,
    KIND_REMLOG,
    KIND_RESTART,
    KIND_TOPOLOGY,
    KIND_TRAJECTORY,
    TrialPayload,
    artifact_class_for,
    collect_trial_payload,
)

__all__ = ("ScopeRerunSource", "DEFAULT_STAGE", "EMITTED_KINDS", "OUTPUT_ARTIFACT_TYPES")

logger = logging.getLogger(__name__)

#: The ``stage`` a production ``LambdaMDRun`` carries.  It is ``LambdaMDRun``'s own
#: default (``mdalchemical.py:2026``) and none of the six production flows overrides
#: it for the trial node, so reproducing it keeps the ``stage`` column of
#: ``ScopeTrialSummaryCSV`` equal to a live run's.  A backup carries no
#: ``RunConfigFile``, so this cannot be recovered from the data.
DEFAULT_STAGE = "vdw"

#: Kinds this node turns into artifacts, in emission order.  ``KIND_AUXILIARY``
#: (``.mdin``, ``lambda.sch``, the groupfile, ``rest.in``) is staged on disk beside
#: them but never becomes an artifact: nothing downstream consumes it, and every one
#: of those filenames is a filename-resolution hazard.
EMITTED_KINDS: tuple[str, ...] = (
    KIND_TOPOLOGY,
    KIND_TRAJECTORY,
    KIND_RESTART,
    KIND_MDOUT,
    KIND_REFERENCE,
    KIND_REMLOG,
)

#: Kinds whose files are symlinked into ``work_dir`` instead of copied.  Endpoint
#: trajectories are the only thing in a backup large enough for the distinction to
#: matter, and every consumer opens them read-only through ``mda.Universe``.
_LINKED_KINDS: frozenset[str] = frozenset({KIND_TRAJECTORY})

#: Copied onto every emitted artifact, mirroring what
#: ``BaseLambdaMDWorkNode.fill_output_artifacts`` preserves on a live run.
_PROVENANCE_ATTRS = ("stage", "trial", "reverse")

#: Per-kind constructor arguments.
#:
#: ``BaseMdoutStates`` defaults to ``check=True``, which greps every member for
#: ``"Total wall time:"`` and raises ``BadMDout`` otherwise.  That check is right for
#: a *live* run, where it catches an MD job that died.  Here it is wrong twice over:
#: the run being read already finished (or did not, months ago, and nothing this node
#: does can change that), and the only thing amberscope reads off a ``BaseMdoutStates``
#: is the ``stage``/``trial``/``reverse`` stamp -- which this node sets itself.
#: Leaving the check on would make one truncated ``.mdout`` in an archive discard an
#: otherwise perfectly analyzable trajectory.
_ARTIFACT_KWARGS: dict[str, dict[str, Any]] = {KIND_MDOUT: {"check": False}}


#: Every artifact type this node may emit.
#:
#: ``@worknodehelper`` validates each output artifact against this tuple and raises
#: ``WorkNodeError`` when one is not an instance -- **after** ``_run`` returned, so a
#: too-narrow declaration is invisible to a test that calls ``_run`` directly and only
#: surfaces once a real pipeline runs the node. Named here rather than inlined so the
#: declaration is assertable. Mirrors what ``LambdaMDRun`` declares, minus what a
#: backup does not carry as an artifact (the schedule, the groupfile, the ``.mdin``
#: set and the NMR restraints are staged on disk but never emitted).
OUTPUT_ARTIFACT_TYPES: tuple[type, ...] = (
    BaseTopologyFile,
    BaseTrajectoryStatesFile,
    BaseRestartStatesFile,
    BaseMdoutStates,
    BaseStructureReferenceFile,
    Remlog,
)


@worknodehelper(
    file_exists=True,
    # This node hangs off `Pipeline.root`, which hands it the seed artifacts. It reads
    # none of them -- the payload comes off disk -- so the input contract is as wide
    # and as un-demanding as it can be.
    input_artifact_types=(BaseArtifact,),
    output_artifact_types=OUTPUT_ARTIFACT_TYPES,
    need_all_input_artifacts=False,
)
class ScopeRerunSource(BaseSingleWorkNode):
    """Emit one archived trial's artifacts, standing in for its ``LambdaMDRun``.

    Parameters
    ----------
    wnid : str
        Work node id.  Pass the **reconstructed** production id
        (``t{trial}_{leg}_{flowname}``) -- see
        :func:`amberscope.rerun.keys.md_node_id`.  It is what every injected
        analysis node id, report filename and uploaded S3 key derives from.
    *args
        Forwarded to :class:`~amberstudio.worknodes.BaseSingleWorkNode`.
    trial_dir : str or Path
        The staged ``__trials__/t{trial}_{leg}/`` directory.
    trial : int
        Trial number, exposed as an instance attribute because
        ``amberscope.injection.selectors._describe`` reads it off the instance
        before falling back to the wnid regex.
    leg : str
        Backup leg name, kept verbatim (``binder_src`` stays distinct from
        ``binder_dst``).
    env : str
        Injection environment -- ``"complex"`` or ``"binder"``.  Both CBFE binder
        legs must collapse to ``binder`` here, or environment gating silently does
        not apply and ``_protein_rmsd`` gets built on a ligand-in-water box.
    stage : str, default :data:`DEFAULT_STAGE`
    reverse : bool, default False
    exchange : bool, default False
        Whether the original trial ran with Hamiltonian exchange.  Read at
        DAG-build time by ``amberscope.injection.selectors.exchange_trials``, so it
        must be set at construction -- pass ``bool(payload.of_kind(KIND_REMLOG))``.
    target : {"protein", "nucleic"}, default ``"protein"``
        Which complex artifact family to instantiate.  A backup carries no
        ``RunConfigFile``, so this is not recoverable from the data.
    **kwargs
        Forwarded to :class:`~amberstudio.worknodes.BaseSingleWorkNode`.

    Raises
    ------
    ValueError
        If ``env`` is not ``"complex"`` or ``"binder"``.

    Examples
    --------
    >>> node = ScopeRerunSource(  # doctest: +SKIP
    ...     "t1_complex_abfeproduction",
    ...     trial_dir="/stage/jmc28-a1b2c3d4-2026-06-30/__trials__/t1_complex",
    ...     trial=1,
    ...     leg="complex",
    ...     env="complex",
    ...     exchange=True,
    ... )
    >>> node.trial, node.env, node.exchange  # doctest: +SKIP
    (1, 'complex', True)
    """

    def __init__(
        self,
        wnid: str,
        *args: Any,
        trial_dir: dirpath_t,
        trial: int,
        leg: str,
        env: str,
        stage: str = DEFAULT_STAGE,
        reverse: bool = False,
        exchange: bool = False,
        target: str = "protein",
        **kwargs: Any,
    ) -> None:
        super().__init__(wnid=wnid, *args, **kwargs)
        if env not in ("complex", "binder"):
            err_msg = f"`env` must be 'complex' or 'binder'. Got: {env!r}"
            raise ValueError(err_msg)
        self.trial_dir = Path(trial_dir)
        self.trial = int(trial)
        self.leg = leg
        self.env = env
        self.stage = stage
        self.reverse = bool(reverse)
        self.exchange = bool(exchange)
        self.target = target

    def read_payload(self) -> TrialPayload:
        """Classify the staged trial directory.

        Returns
        -------
        TrialPayload

        Raises
        ------
        FileNotFoundError
            When ``trial_dir`` does not exist -- a staged tree that was moved or
            cleaned between DAG construction and execution.
        """
        if not self.trial_dir.is_dir():
            err_msg = f"{self.id} cannot read its staged trial directory: {self.trial_dir} does not exist."
            self.node_logger.error(err_msg)
            raise FileNotFoundError(err_msg)
        return collect_trial_payload(self.trial_dir, trial=self.trial, leg=self.leg, env=self.env)

    def _materialize(self, payload: TrialPayload) -> dict[str, list[Path]]:
        """Copy or link every emitted kind from the trial directory into ``work_dir``.

        Trajectories are symlinked with **relative** targets, so the staged tree can
        be moved or archived without the links going dangling -- the same rule
        ``ScopeStateSlice`` follows, and for the same reason.  Everything else is
        copied, because it is small and because a copy is what makes ``work_dir``
        self-contained for the artifacts that get parsed rather than streamed.

        Returns
        -------
        dict[str, list[Path]]
            The materialized paths, keyed by kind.
        """
        materialized: dict[str, list[Path]] = {}
        for kind in EMITTED_KINDS:
            for source in payload.of_kind(kind):
                destination = Path(self.work_dir, source.name)
                if destination.is_symlink() or destination.exists():
                    # A previous run's link must go before a copy: `shutil.copy2`
                    # opens the destination with `open(dst, "wb")` and would write
                    # *through* the leftover link into the staged source.
                    destination.unlink()
                if kind in _LINKED_KINDS:
                    destination.symlink_to(Path(os.path.relpath(source, start=destination.parent)))
                else:
                    shutil.copy2(source, destination)
                materialized.setdefault(kind, []).append(destination)
        return materialized

    def _build_artifacts(self, materialized: dict[str, list[Path]]) -> list[BaseArtifact]:
        """Instantiate one artifact per emitted kind from the materialized paths.

        The ``*States`` classes discover their own members by globbing
        ``work_dir``, so only the lowest-lambda member is passed as the
        representative -- exactly how ``artifactmap.yaml`` resolution instantiates
        them (``ArtifactMap._instantiate_entry``).
        """
        artifacts: list[BaseArtifact] = []
        for kind in EMITTED_KINDS:
            paths = sorted(materialized.get(kind, []))
            if not paths:
                continue
            artifact_cls = artifact_class_for(kind, self.env, self.target)
            artifact = artifact_cls(paths[0], **_ARTIFACT_KWARGS.get(kind, {}))
            self.node_logger.info(
                "%s emitting %s (%s) from %d file(s).", self.id, artifact_cls.__name__, kind, len(paths)
            )
            artifacts.append(artifact)
        return artifacts

    def _stamp(self, artifact: BaseArtifact) -> BaseArtifact:
        """Copy ``stage`` / ``trial`` / ``reverse`` onto ``artifact``.

        ``ScopeStateSlice._read_provenance`` reads these off the incoming
        ``BaseMdoutStates``, so without them a rerun's ``ScopeTrialSummaryCSV`` would
        carry empty ``trial`` and ``stage`` columns where a live run's carries values.
        """
        for attr in _PROVENANCE_ATTRS:
            setattr(artifact, attr, getattr(self, attr))
        return artifact

    def _run(self, *args: Any, cwd: dirpath_t, sysname: str, **kwargs: Any) -> ArtifactContainer:
        """Materialize the archived trial into ``work_dir`` and emit its artifacts.

        Parameters
        ----------
        cwd : dirpath_t
            Pipeline working directory (unused; this node writes into ``work_dir``).
        sysname : str
            System identifier for the emitted container.

        Returns
        -------
        ArtifactContainer

        Raises
        ------
        ValueError
            When the staged trial carries no topology or no trajectory -- the two
            things every downstream analysis chain requires.
        """
        del args, cwd, kwargs

        payload = self.read_payload()
        if not payload.is_complete:
            err_msg = (
                f"{self.id} found no {'topology' if not payload.of_kind(KIND_TOPOLOGY) else 'trajectory'} "
                f"in {self.trial_dir} (kinds present: {sorted(payload.files)}). A backup trial without "
                "both cannot be re-analyzed."
            )
            self.node_logger.error(err_msg)
            raise ValueError(err_msg)

        materialized = self._materialize(payload)
        artifacts = [self._stamp(artifact) for artifact in self._build_artifacts(materialized)]
        self.output_artifacts = ArtifactContainer(sysname, artifacts)
        return self.output_artifacts

    def _try_and_skip(self, sysname: str) -> bool:
        """Never skip.

        The whole body of this node is a handful of ``symlink``/``copy2`` calls over
        already-local files, so re-running it costs nothing measurable -- while
        skipping it would leave ``output_artifacts`` to be rebuilt from a
        ``work_dir`` that may have been pruned between runs.
        """
        del sysname
        return False

    def fill_output_artifacts(self, sysname: str) -> ArtifactContainer:
        """Rebuild the emitted container from ``work_dir`` without re-materializing.

        Parameters
        ----------
        sysname : str

        Returns
        -------
        ArtifactContainer
        """
        payload = collect_trial_payload(self.work_dir, trial=self.trial, leg=self.leg, env=self.env)
        materialized = {kind: payload.of_kind(kind) for kind in EMITTED_KINDS}
        artifacts = [self._stamp(artifact) for artifact in self._build_artifacts(materialized)]
        self.output_artifacts = ArtifactContainer(sysname, artifacts)
        return self.output_artifacts
