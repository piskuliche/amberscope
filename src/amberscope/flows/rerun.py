"""The analysis graph a re-analysis run builds over a staged S3 backup.

``ScopeRerunFlow`` is deliberately thin: it plants one
:class:`~amberscope.worknodes.rerunsource.ScopeRerunSource` per archived
``(trial, leg)`` and then hands the whole thing to
:func:`~amberscope.injection.inject.inject_analysis`.  Everything downstream --
the slices, the analysis chains, the collector, the reporter, the S3 uploader --
is built by the *same* code path a live run uses, which is the only way the two
can be guaranteed to agree.

Why a closure selector
----------------------

``inject_analysis``'s default selector is
:func:`~amberscope.injection.selectors.production_trials`, which funnels through
``select_lambda_nodes`` and its ``isinstance(node, LambdaMDRun)`` test.  A
``ScopeRerunSource`` is not a ``LambdaMDRun`` and must not pretend to be one, so
this module supplies :func:`rerun_selector` instead: ``select`` is already a
first-class parameter, and a closure over the known sources bypasses the
``isinstance`` test with **no amberstudio change**.

Why the node ids matter
-----------------------

``inject_analysis`` builds every work node id as
``f"{wnid_prefix}_{factory}_{target_node.node.id}"``, and ``BaseS3Backup`` turns
each uploading node's id into an S3 key component.  So the id of the source node
*is* the published key set.  All six production flows name their production trial
``f"t{trial}_{leg}_{flowname}"``, and
:func:`~amberscope.rerun.keys.md_node_id` reconstructs exactly that -- which is
what lets ``tests/flows/test_rerun_key_equivalence.py`` assert that a rerun's
node-id set equals a live injection's, without running any MD.

If the reconstruction is nonetheless wrong, nothing breaks *functionally*: it is
cosmetic-but-permanently-visible in node directory names, report filenames and
``manifest_name``.  No CSV content changes -- ``SUMMARY_HEADER`` is
``env,trial,stage,lambda,metric,frame,time_ps,value``, all sourced from
``TargetNode`` fields this module sets explicitly.
"""

from __future__ import annotations

import logging
from typing import Any, Mapping, Optional, Sequence, Union

import networkx as nx

from amberstudio.flows import BaseFlow
from amberstudio.worknodes import BaseWorkNode

from amberscope.injection.inject import InjectionResult, inject_analysis
from amberscope.injection.selectors import TargetNode
from amberscope.injection.spec import AnalysisSpec, LigandTarget
from amberscope.rerun.ligands import check_leg_ligand_scope
from amberscope.rerun.stage import KIND_REMLOG, StagedRun, StagedTrial
from amberscope.worknodes.rerunsource import ScopeRerunSource

__all__ = ("ScopeRerunFlow", "build_rerun_sources", "rerun_selector")

logger = logging.getLogger(__name__)


def rerun_selector(sources: Sequence[ScopeRerunSource]):
    """Return a selector that yields one :class:`TargetNode` per source.

    Parameters
    ----------
    sources : Sequence[ScopeRerunSource]
        The nodes to attach analysis to, in the order they should be injected.

    Returns
    -------
    Callable[[networkx.DiGraph], list[TargetNode]]
        A closure ignoring the graph it is handed -- the sources are already
        known, so there is nothing to discover.

    Notes
    -----
    ``kind="lambda"`` is what makes ``inject_analysis`` build one
    :class:`~amberscope.worknodes.stateslice.ScopeStateSlice` per requested
    window; a ``ScopeRerunSource`` emits ``BaseTrajectoryStatesFile``, exactly as
    a ``LambdaMDRun`` does, so the alchemical path is the correct one.

    ``env`` is taken off the instance rather than parsed out of the node id.  A
    :class:`~amberscope.worknodes.rerunsource.ScopeRerunSource` id is the
    *reconstructed* production id, so ``TRIAL_WNID_RE`` would in fact parse it --
    but a rerun already knows the leg from the backup key it was staged from, and
    reading a value it holds is strictly better than re-deriving it.

    (An earlier version of this comment claimed the regex leaves CBFE's
    ``binder_src`` / ``binder_dst`` legs unparsed with ``env=None``, and therefore
    ungated.  That was wrong: the alternation matches, yielding ``env="binder"``.
    The conclusion -- take ``env`` off the instance -- is unchanged; the reason was
    not.  Leg-aware parsing now lives in
    :func:`~amberscope.injection.selectors.parse_trial_leg`.)
    """
    ordered = tuple(sources)

    def _select(dag: nx.DiGraph) -> list[TargetNode]:
        del dag
        return [
            TargetNode(
                node=source,
                kind="lambda",
                env=source.env,
                trial=source.trial,
                stage=source.stage,
                reverse=source.reverse,
            )
            for source in ordered
        ]

    return _select


def build_rerun_sources(staged: StagedRun, *, target: str = "protein") -> list[ScopeRerunSource]:
    """Build one :class:`ScopeRerunSource` per staged trial, in ``(trial, leg)`` order.

    Parameters
    ----------
    staged : StagedRun
        As returned by :func:`~amberscope.rerun.stage.stage_run_group`.
    target : {"protein", "nucleic"}, default ``"protein"``
        Which complex artifact family to instantiate.  A backup carries no
        ``RunConfigFile``, so this is not recoverable from the data.

    Returns
    -------
    list[ScopeRerunSource]

    Notes
    -----
    ``exchange`` is derived from the payload rather than assumed: a remlog is only
    written when the original ``LambdaMDRun`` ran with ``exchange=True``, and
    :func:`~amberscope.injection.selectors.exchange_trials` reads the flag off the
    instance at DAG-build time to decide whether a replica-exchange spec has
    anything to chew on.
    """
    sources: list[ScopeRerunSource] = []
    for trial in sorted(staged.trials, key=lambda t: (t.trial, t.leg)):
        sources.append(_source_for(trial, target=target))
    return sources


def _source_for(trial: StagedTrial, *, target: str) -> ScopeRerunSource:
    """Build the source node for one staged trial."""
    return ScopeRerunSource(
        trial.node_id,
        trial_dir=trial.directory,
        trial=trial.trial,
        leg=trial.leg,
        env=trial.env,
        exchange=bool(trial.payload.of_kind(KIND_REMLOG)),
        target=target,
    )


class ScopeRerunFlow(BaseFlow):
    """Analysis over archived trials, wired exactly as a live run's injection.

    Parameters
    ----------
    name : str, default ``"scopererun"``
        Flow name.  It is **not** part of any analysis node id -- those are built
        from the source nodes' reconstructed production ids -- so changing it
        cannot change the published S3 key set.
    sources : Sequence[ScopeRerunSource]
        One per archived ``(trial, leg)``; see :func:`build_rerun_sources`.
    spec : AnalysisSpec, optional
        Defaults to ``AnalysisSpec.default()``.
    states : Sequence[str or float], default ``("first", "last")``
        Lambda windows to slice.  A backup only holds the **endpoints**, so an
        explicit intermediate value has nothing to resolve against; the runner
        validates this before staging (see
        :meth:`~amberscope.rerun.stage.TrialPayload.trajectory_lambdas`).
    collect, report : bool, default True
        Append the shared collector / reporter.  One pipeline per (run group ×
        system) gives exactly one of each, spanning every trial and leg -- the
        live shape, for free.
    wnid_prefix : str, default ``"scope"``
        Must match the live run's for the key sets to agree.
    skippable, link_trajectory, enforce_env, fails_system
        Forwarded verbatim to :func:`inject_analysis`.
    s3_analysis_url, s3_mover, s3_analysis_kwargs
        Forwarded verbatim to :func:`inject_analysis`.  ``s3_analysis_kwargs`` is
        how a rerun pins ``unique_hash`` / ``date_str`` and selects
        :class:`~amberscope.worknodes.s3analysis.ScopeRerunS3AnalysisBackup`.
    ligands : Sequence[LigandTarget], default ``()``
        Forwarded verbatim to :func:`inject_analysis`, which runs every
        ``@per_ligand`` factory once per entry.  This is the dual-topology RBFE
        case; :func:`~amberscope.injection.inject.dual_topology_ligands` builds the
        usual pair.  The default ``()`` reproduces the previous graph node for node
        and wnid for wnid, which is what makes it safe to add.

        A list of two or more is refused up front for a selection that includes a
        CBFE ``binder_src``/``binder_dst`` leg -- see
        :func:`~amberscope.rerun.ligands.check_leg_ligand_scope`.  Refused here and
        not partitioned, because a flow *is* one graph: it is
        :class:`~amberscope.rerun.runner.S3BackupAnalysisRunner` that splits such a
        selection, and it does so by building one ``ScopeRerunFlow`` per
        ligand-coherent partition -- each of which passes this check.

    Attributes
    ----------
    sources : list[ScopeRerunSource]
    ligands : tuple[LigandTarget, ...]
    injection : InjectionResult
        The full result, including ``provenance`` and ``skipped``.
    analysis_nodes, collector, reporter, s3_analysis_node
        Convenience aliases onto :attr:`injection`.

    Raises
    ------
    ValueError
        If ``sources`` is empty, if two sources share a node id, or if two or more
        ``ligands`` are aimed at a single-ligand CBFE leg.

    Examples
    --------
    >>> from amberscope.worknodes.rerunsource import ScopeRerunSource
    >>> source = ScopeRerunSource(  # doctest: +SKIP
    ...     "t1_complex_abfeproduction",
    ...     trial_dir="/stage/__trials__/t1_complex",
    ...     trial=1, leg="complex", env="complex",
    ... )
    >>> flow = ScopeRerunFlow(sources=[source], spec=AnalysisSpec.ligand_rmsd())  # doctest: +SKIP
    >>> sorted(n.id for n in flow.analysis_nodes)  # doctest: +SKIP
    ['scope_ligand_rmsd_t1_complex_abfeproduction_first', ...]
    """

    def __init__(
        self,
        name: str = "scopererun",
        *,
        sources: Sequence[ScopeRerunSource] = (),
        spec: Optional[AnalysisSpec] = None,
        states: Sequence[Union[str, float]] = ("first", "last"),
        collect: bool = True,
        report: bool = True,
        wnid_prefix: str = "scope",
        skippable: bool = True,
        link_trajectory: str = "auto",
        enforce_env: bool = True,
        fails_system: bool = False,
        s3_analysis_url: Optional[str] = None,
        s3_mover: Optional[Any] = None,
        s3_analysis_kwargs: Optional[Mapping[str, Any]] = None,
        ligands: Sequence[LigandTarget] = (),
    ) -> None:
        super().__init__(name)
        self.sources: list[ScopeRerunSource] = list(sources)
        if not self.sources:
            raise ValueError(
                f"{type(self).__name__} needs at least one ScopeRerunSource; "
                "an empty flow would launch a pipeline that analyses nothing."
            )
        duplicates = _duplicate_ids(self.sources)
        if duplicates:
            raise ValueError(
                f"Duplicate ScopeRerunSource ids: {sorted(duplicates)}. Every archived "
                "(trial, leg) reconstructs to one production node id, and two nodes "
                "sharing an id would collide in the DAG and in the published S3 keys."
            )

        # Guard A, at the one layer that can express it: `ScopeRerunSource.leg` keeps
        # `binder_src`/`binder_dst` distinct, while the injector collapses both into a
        # single `binder` environment and takes one flat ligand list for every target.
        # Raised before the DAG is built, so nothing is created for a refused run.
        self.ligands: tuple[LigandTarget, ...] = tuple(ligands)
        check_leg_ligand_scope({source.leg for source in self.sources}, self.ligands)

        self.spec = AnalysisSpec.default() if spec is None else spec

        for source in self.sources:
            self.dag.add_edge(self.root, source)

        # Everything below `root -> source` is built by the live injector. A rerun that
        # wired its own analysis chain would drift from a live run silently, one release
        # at a time; this way it cannot drift at all.
        self.injection: InjectionResult = inject_analysis(
            self,
            self.spec,
            select=rerun_selector(self.sources),
            states=states,
            collect=collect,
            report=report,
            wnid_prefix=wnid_prefix,
            skippable=skippable,
            link_trajectory=link_trajectory,
            enforce_env=enforce_env,
            fails_system=fails_system,
            s3_analysis_url=s3_analysis_url,
            s3_mover=s3_mover,
            s3_analysis_kwargs=s3_analysis_kwargs,
            ligands=ligands,
        )

        if self.injection.skipped:
            logger.info(
                "%s: %d factories were gated out by environment capability; see InjectionResult.skipped.",
                self.name,
                len(self.injection.skipped),
            )

    @property
    def analysis_nodes(self) -> list[BaseWorkNode]:
        """Every analysis node the injector created."""
        return self.injection.analysis_nodes

    @property
    def slices(self) -> list[BaseWorkNode]:
        """Every :class:`ScopeStateSlice` the injector created."""
        return self.injection.slices

    @property
    def collector(self) -> Optional[BaseWorkNode]:
        """The single :class:`ScopeTrialCollector`, when ``collect`` was on."""
        return self.injection.collector

    @property
    def reporter(self) -> Optional[BaseWorkNode]:
        """The single :class:`ScopeTrialReport`, when ``report`` was on."""
        return self.injection.reporter

    @property
    def s3_analysis_node(self) -> Optional[BaseWorkNode]:
        """The side-branch uploader, when ``s3_analysis_url`` was given."""
        return self.injection.s3_analysis_node

    def uploading_node_ids(self) -> list[str]:
        """Return the ids of every node whose outputs reach the analysis uploader.

        Each becomes one ``<node_id>-<sysname>-<hash>-<date>/`` directory in S3
        (``BaseS3Backup._build_backup_name``), so this is the published key set
        minus the run-group prefix and the bare script object.

        Returns
        -------
        list[str]
            Sorted, de-duplicated.
        """
        node_ids = {node.id for node in self.analysis_nodes}
        for node in (self.collector, self.reporter):
            if node is not None:
                node_ids.add(node.id)
        return sorted(node_ids)


def _duplicate_ids(sources: Sequence[ScopeRerunSource]) -> set[str]:
    """Return the ids appearing more than once in ``sources``."""
    seen: set[str] = set()
    duplicates: set[str] = set()
    for source in sources:
        if source.id in seen:
            duplicates.add(source.id)
        seen.add(source.id)
    return duplicates
