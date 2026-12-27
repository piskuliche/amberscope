"""Attach analysis subgraphs to an existing amberstudio flow or pipeline.

``inject_analysis`` generalizes the hand-wired per-``MDRun`` fan-out that today
lives only inside ``amberstudio.flows.roerelax.FlowRoeRelax`` (its ``analyze``
branch), so an analysis chain can be bolted onto **any** flow -- notably
``FlowABFEProduction`` -- without editing the flow itself.

Wiring rules
------------
* ``kind == "md"`` -- analysis nodes attach directly.  ``MDRun`` already emits
  topology, trajectory, and reference.
* ``kind == "lambda"`` -- one
  :class:`~amberscope.worknodes.stateslice.ScopeStateSlice` is inserted per
  requested window, and the analysis nodes hang off *the slice*.
* **One analysis chain per (target, window).**  Two slices feeding a single
  analysis node would both emit e.g. ``ComplexProteinLigandTrajectoryNC`` and
  trip the ancestor-collision guard in
  ``amberstudio.schedulers.schedulers.BaseScheduler.get_output_from_ancestors``.
* **Two levels, then fan-in.**  ``spec.factories`` hang off the source;
  ``spec.derived_factories`` hang off *one named factory's node* (via the
  ``amberscope.injection.spec.derives_from`` marker), for analyses that read
  another node's output rather than the trajectory -- ``ContactFrequencySummary``
  and ``ContactBarcodePlot`` both consume ``ProLIFContactsCSVFile``.
  ``spec.terminal_factories`` then fan in from both levels.  Derived nodes reach
  the terminal report and ``ScopeS3AnalysisBackup``, but deliberately *not*
  ``ScopeTrialCollector``, which excludes frame-reduced tables by design.

Cost arithmetic
---------------
``FlowABFEProduction`` with the shipped defaults has 4 complex + 2 binder
production trials.  With ``states=("first", "last")``, ``AnalysisSpec.default()``
(6 factories + 2 derived) and the default ``enforce_env=True``, the complex leg
keeps all 6 factories and both derived nodes while the ligand-only binder leg
keeps just ``ligand_rmsd``, so that is
``4 x 2 x (1 + 6 + 2) + 2 x 2 x (1 + 1) = 80`` new work nodes, plus a collector
and a report.  Keep ``AnalysisSpec.default()`` lean, and narrow
``select``/``states`` when the graph gets uncomfortable.

Environment gating
------------------
Every factory declares which capabilities it needs (``protein``/``ligand``/``water``)
via ``amberscope.injection.spec.requires``, and every environment declares what it
physically contains via ``amberscope.injection.selectors.ENV_CAPABILITIES``.  Nodes
that the target's environment cannot satisfy are never created -- a protein RMSD on a
ligand-in-water ``binder`` leg would only fail with ``Protein selection matched 0
atoms``.  Analysis is a diagnostic side branch, so created nodes also default to
``fails_system=False``: a failing analysis node does not poison its system, so every
free-energy node downstream of it still runs.  It is **not** silent, though: the
scheduler keeps it ``FAILED`` and ``BaseScheduler.launch`` ends with a
:class:`~amberstudio.primitives.PipelineRunError` listing it once the whole DAG has
run.  A caller that wants the free-energy result despite a broken diagnostic catches
that error and reads ``scheduler.failures``.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field, replace
from typing import Any, Callable, Mapping, Optional, Protocol, Sequence, Union

import networkx as nx

from amberstudio.pipeline import Pipeline
from amberstudio.flows import BaseFlow
from amberstudio.worknodes import BaseWorkNode, ResultsH5Archive

from amberscope.injection.legs import check_leg_ligand_scope, ligands_for_leg
from amberscope.injection.selectors import TargetNode, production_trials
from amberscope.injection.spec import (
    AnalysisSpec,
    LigandTarget,
    SpecFactory,
    derived_parent,
    is_per_ligand,
    is_target_attached,
    missing_capabilities,
)
from amberscope.worknodes.resultsh5payload import RESULTS_H5_DEFAULT_TIER, RESULTS_H5_TIERS, ScopeResultsH5Payload
from amberscope.worknodes.s3analysis import build_s3_analysis_node
from amberscope.worknodes.stateslice import ScopeStateSlice, lambda_tag
from amberscope.worknodes.trialcollect import ScopeTrialCollector
from amberscope.worknodes.trialreport import ScopeTrialReport

__all__ = (
    "DUAL_TOPOLOGY_LABELS",
    "DUAL_TOPOLOGY_LIGAND1",
    "DUAL_TOPOLOGY_LIGAND2",
    "InjectionResult",
    "dual_topology_ligands",
    "inject_analysis",
    "cbfe_leg_scoped",
    "inject_cbfe_analysis",
    "inject_dual_topology_analysis",
)

Selector = Callable[[nx.DiGraph], list[TargetNode]]

logger = logging.getLogger(__name__)


@dataclass
class InjectionResult:
    """Everything ``inject_analysis`` created, plus per-node trial identity.

    Attributes
    ----------
    targets : list[TargetNode]
        The targets the selector returned.
    slices : list[ScopeStateSlice]
        Adapter nodes created for ``kind == "lambda"`` targets.
    analysis_nodes : list[BaseWorkNode]
        Nodes created from ``AnalysisSpec.factories`` /
        ``AnalysisSpec.terminal_factories``.
    collector : ScopeTrialCollector or None
        The funnel node, when ``collect=True``.
    reporter : ScopeTrialReport or None
        The batch report node, when ``report=True``.
    s3_analysis_node : ScopeS3AnalysisBackup or None
        The side-branch analysis uploader, when ``s3_analysis_url`` was given.
    payloads : list[ScopeResultsH5Payload]
        One per results archive the analysis feeds, each edged into its archive so the
        lightweight outputs land under ``/attachments/amberscope`` of that archive. Empty when
        ``results_h5="off"`` or the target has no ``ResultsH5Archive``.
    provenance : dict[str, dict[str, Any]]
        ``{node_id: {"env", "trial", "stage", "reverse", "lambda"}}`` for every
        created node, so trial identity is never re-derived from ids downstream.
    skipped : list[tuple[str, str, frozenset[str]]]
        ``(target_id, factory_name, missing_capabilities)`` for every factory
        environment gating dropped.  One entry per ``(target, factory)`` pair --
        gating is resolved per target, not per window.  Always empty when
        ``enforce_env=False``.
    """

    targets: list[TargetNode] = field(default_factory=list)
    slices: list[ScopeStateSlice] = field(default_factory=list)
    analysis_nodes: list[BaseWorkNode] = field(default_factory=list)
    collector: Optional[ScopeTrialCollector] = None
    reporter: Optional[ScopeTrialReport] = None
    s3_analysis_node: Optional[Any] = None
    payloads: list[ScopeResultsH5Payload] = field(default_factory=list)
    provenance: dict[str, dict[str, Any]] = field(default_factory=dict)
    skipped: list[tuple[str, str, frozenset[str]]] = field(default_factory=list)

    @property
    def created_nodes(self) -> list[BaseWorkNode]:
        """Every node this injection added, in creation order."""
        nodes: list[BaseWorkNode] = [*self.slices, *self.analysis_nodes]
        if self.collector is not None:
            nodes.append(self.collector)
        if self.reporter is not None:
            nodes.append(self.reporter)
        if self.s3_analysis_node is not None:
            nodes.append(self.s3_analysis_node)
        nodes.extend(self.payloads)
        return nodes

    def __len__(self) -> int:
        return len(self.created_nodes)

    def __repr__(self) -> str:
        return (
            f"<InjectionResult targets={len(self.targets)} slices={len(self.slices)} "
            f"analysis={len(self.analysis_nodes)} collector={self.collector is not None} "
            f"reporter={self.reporter is not None}>"
        )


class _Writer(Protocol):
    """What the injection body needs from a graph: read it, add edges, link terminals, finish.

    ``dag`` must reflect every edge already added, because the body reads its own additions
    back (out-degrees, predecessors, the final acyclicity check).
    """

    dag: nx.DiGraph

    def connect(self, parent: BaseWorkNode, child: BaseWorkNode) -> None: ...  # pragma: no cover

    def link_to_leaf(self, node: BaseWorkNode) -> None: ...  # pragma: no cover

    def finalize(self) -> None: ...  # pragma: no cover


class _GraphWriter:
    """Uniform node/edge insertion over a ``BaseFlow`` or a ``Pipeline``."""

    def __init__(self, target: Union[BaseFlow, Pipeline]) -> None:
        if isinstance(target, BaseFlow):
            self._flow: Optional[BaseFlow] = target
            self._pipeline: Optional[Pipeline] = None
            self.dag = target.dag
        elif isinstance(target, Pipeline):
            self._flow = None
            self._pipeline = target
            self.dag = target.flow
        else:
            raise TypeError(f"`target` must be a BaseFlow or a Pipeline. Got: {type(target).__name__}")

    def connect(self, parent: BaseWorkNode, child: BaseWorkNode) -> None:
        """Add ``parent -> child``, inserting ``child`` into the graph if new."""
        if self._flow is not None:
            self._flow.dag.add_edge(parent, child)
            return
        assert self._pipeline is not None
        if child.id in self._pipeline.node_map:
            self._pipeline.add_edge(parent, child)
        else:
            self._pipeline.append_node(child, old_worknodes=[parent], update_leaves="add")

    def link_to_leaf(self, node: BaseWorkNode) -> None:
        """Attach a terminal node to ``flow.leaf`` (no-op on a ``Pipeline``).

        Injection creates one terminal per ``(target, window)`` and links every
        one of them here, so ``leaf`` routinely gains several parents emitting
        the same artifact type. ``BaseScheduler.get_output_from_ancestors``
        rejects that -- *unless* the entering node declares it takes multiple
        artifacts, in which case it merges the containers instead (the
        ``takes_multiple_artifacts`` branch of that same method). Marking
        ``leaf`` is the correct escape hatch rather than a loosening of a real
        check: ``flow.leaf`` is a ``WorkNodeDummy`` whose ``_run`` iterates *all* input artifacts and
        copies them through, with no type-keyed lookup that two same-typed
        artifacts could make ambiguous. ``ArtifactContainer.__or__``
        concatenates, so every report survives to the leaf rather than one
        displacing another.
        """
        if self._flow is None:
            return
        self._flow.leaf.takes_multiple_artifacts = True
        self._flow.leaf.takes_multiple_nodes = True
        self._flow.dag.add_edge(node, self._flow.leaf)

    def finalize(self) -> None:
        """Recompute ``Pipeline.leaves`` from the graph (no-op on a ``BaseFlow``).

        ``Pipeline.append_node(..., update_leaves="add")`` only appends the new node to
        ``self.leaves``; it never drops the parent that just gained a child. ``"replace"`` is
        not a fix either, because terminal fan-in reaches existing nodes through
        ``Pipeline.add_edge``, which does not touch ``leaves`` at all. Both paths leave stale
        non-leaves behind, which would misdirect any later ``append_node`` call that relies on
        the default ``old_worknodes=()`` and would make ``distributed.py`` download work
        directories for nodes that are not terminal. Deriving the set from out-degree is
        authoritative regardless of how each edge was added.
        """
        if self._pipeline is None:
            return
        self._pipeline.leaves = [node for node in self.dag.nodes if self.dag.out_degree(node) == 0]


def _check_unique_labels(ligands: Sequence[LigandTarget], *, where: str) -> None:
    """Reject duplicate ligand labels; they name the outputs.

    Applied per resolved pass-set rather than once per call, because with per-target
    ligands a caller can hand two different targets two different lists.
    """
    labels = [ligand.label for ligand in ligands]
    if len(set(labels)) != len(labels):
        duplicates = sorted({label for label in labels if labels.count(label) > 1})
        raise ValueError(f"{where} labels must be unique; they name the outputs. Duplicated: {duplicates}")


def _passes_for(
    target_node: TargetNode,
    call_wide: tuple[Optional[LigandTarget], ...],
) -> tuple[Optional[LigandTarget], ...]:
    """Resolve which ligand passes one target gets.

    A target's own :attr:`~amberscope.injection.selectors.TargetNode.ligands` wins over
    the call-wide list; an empty one -- every caller that predates per-leg scoping --
    falls through to it unchanged, so those graphs are built exactly as before.

    Parameters
    ----------
    target_node : TargetNode
    call_wide : tuple[LigandTarget or None, ...]
        The call's own ``ligands``, already normalised to ``(None,)`` when empty.

    Returns
    -------
    tuple[LigandTarget or None, ...]
        Never empty: a target whose own list is empty takes ``call_wide``, and
        ``call_wide`` is never empty either.
    """
    if not target_node.ligands:
        return call_wide
    _check_unique_labels(target_node.ligands, where=f"`TargetNode.ligands` for {target_node.id}")
    return tuple(target_node.ligands)


def _factory_name(factory: Callable[..., Any]) -> str:
    """Derive a stable wnid component from a factory callable."""
    name = getattr(factory, "__name__", None)
    if name is None:
        name = getattr(getattr(factory, "func", None), "__name__", "node")
    return str(name).lstrip("_")


def _window_provenance(target: TargetNode, window: Optional[Union[str, float]]) -> dict[str, Any]:
    """Build the provenance mapping for one ``(target, window)`` pair."""
    entry: dict[str, Any] = dict(target.key())
    entry["lambda"] = "" if window is None else str(window)
    entry["source"] = target.node.id
    return entry


def _origin_targets(
    dag: nx.DiGraph, node: BaseWorkNode, target_nodes: set[BaseWorkNode], created: set[BaseWorkNode]
) -> set[BaseWorkNode]:
    """The selected target nodes an injected node descends from, walking back through injected nodes only.

    Walking only through injected nodes keeps the answer local: a production node of a later trial
    or a chained flow is never crossed, so an analysis node maps to the trial it actually observes.
    """
    origins: set[BaseWorkNode] = set()
    stack, seen = [node], {node}
    while stack:
        current = stack.pop()
        for parent in dag.predecessors(current):
            if parent in target_nodes:
                origins.add(parent)
            elif parent in created and parent not in seen:
                seen.add(parent)
                stack.append(parent)
    return origins


def _attach_results_h5_payloads(
    writer: "_Writer",
    result: InjectionResult,
    *,
    archives: Optional[Sequence[BaseWorkNode]],
    tier: str,
    wnid_prefix: str,
    attrs: Mapping[str, Any],
) -> None:
    """Create one ``ScopeResultsH5Payload`` per fed archive and edge it into that archive.

    An archive is "fed" when it has a successor -- the flow's leaf, or the next flow of a pipeline.
    ASFE's reweight-analysis archive has none: it is a side branch over the replay analysis, which
    injection never targets. Each analysis node goes to the *nearest* archive downstream of its
    target: the pipeline chains flows leaf to root, so a trial of the first flow is also an ancestor
    of every later flow's archive, and "an ancestor of" alone would copy it into all of them. The
    collector pools every target, so it joins a payload only when all of its parents went to that one
    archive.
    """
    dag = writer.dag
    if archives is None:
        archives = [n for n in dag.nodes if isinstance(n, ResultsH5Archive) and dag.out_degree(n) > 0]
    archives = sorted(archives, key=lambda n: n.id)
    if not archives or not result.analysis_nodes:
        return
    ancestors = {archive: nx.ancestors(dag, archive) for archive in archives}
    target_nodes = {t.node for t in result.targets}
    created = set(result.created_nodes)

    def _nearest(origins: set[BaseWorkNode]) -> list[BaseWorkNode]:
        if not origins:
            return []
        reached = [a for a in archives if origins <= ancestors[a]]
        return [a for a in reached if not any(b is not a and b in ancestors[a] for b in reached)]

    inputs: dict[BaseWorkNode, list[BaseWorkNode]] = {archive: [] for archive in archives}
    #: The archives the collector's parents went to; it follows them only when that is one archive.
    collector_homes: set[BaseWorkNode] = set()
    for node in result.analysis_nodes:
        homes = _nearest(_origin_targets(dag, node, target_nodes, created))
        for archive in homes:
            inputs[archive].append(node)
        if result.collector is not None and dag.has_edge(node, result.collector):
            collector_homes |= set(homes) if homes else {node}
    if result.collector is not None and len(collector_homes) == 1:
        (home,) = collector_homes
        if home in inputs:
            inputs[home].append(result.collector)

    for archive in archives:
        if not inputs[archive]:
            continue
        payload = ScopeResultsH5Payload(
            wnid=f"{wnid_prefix}_results_h5_{archive.id}",
            tier=tier,
            attrs=attrs,
        )
        for parent in inputs[archive]:
            writer.connect(parent, payload)
        writer.connect(payload, archive)
        result.payloads.append(payload)


def inject_analysis(
    target: Union[BaseFlow, Pipeline],
    spec: AnalysisSpec = AnalysisSpec.default(),
    *,
    select: Selector = production_trials,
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
    results_h5: str = RESULTS_H5_DEFAULT_TIER,
) -> InjectionResult:
    """Attach per-target analysis subgraphs to an existing flow or pipeline.

    Parameters
    ----------
    target : BaseFlow or Pipeline
        Graph to mutate **in place**.
    spec : AnalysisSpec, default ``AnalysisSpec.default()``
        Which analysis nodes to create per ``(target, window)``.
    select : Callable[[nx.DiGraph], list[TargetNode]], default ``production_trials``
        Selector deciding where to attach.
    states : Sequence[str or float], default ``("first", "last")``
        Lambda windows to slice.  Only used for ``kind == "lambda"`` targets;
        each entry is resolved at run time by ``ScopeStateSlice``.
    collect : bool, default True
        Append a :class:`~amberscope.worknodes.trialcollect.ScopeTrialCollector`
        funnel over every created analysis node.
    report : bool, default True
        Append a :class:`~amberscope.worknodes.trialreport.ScopeTrialReport`
        after the collector.  Ignored when ``collect`` is False.
    wnid_prefix : str, default ``"scope"``
        Prefix for every created work node id.
    skippable : bool, default True
        ``skippable`` forwarded to the collector and reporter.  Analysis nodes
        keep whatever their factory sets.
    link_trajectory : {"auto", "always", "never"}, default ``"auto"``
        Forwarded to every created
        :class:`~amberscope.worknodes.stateslice.ScopeStateSlice`.  ``"auto"``
        symlinks the sliced trajectory for local execution and copies it when the
        node has a ``remote_server``; ``"always"`` always symlinks; ``"never"``
        always copies.  See ``ScopeStateSlice`` for the hazards symlinks introduce.
    enforce_env : bool, default True
        Drop factories the target's environment cannot satisfy, using
        :meth:`AnalysisSpec.factories_for` against
        :data:`~amberscope.injection.selectors.ENV_CAPABILITIES`.  A ligand-only
        ``binder`` leg therefore never gets protein analyses, which would fail with
        ``Protein selection matched 0 atoms``.  A target whose factories gate down
        to nothing gets **no nodes at all**, not even a
        :class:`~amberscope.worknodes.stateslice.ScopeStateSlice` -- an orphan slice
        would become a graph leaf and copy trajectories for nodes that do not exist.
        Targets with an unknown or undeterminable ``env`` are never gated.
        Set to ``False`` to build every factory regardless of environment.
    fails_system : bool, default False
        Value assigned to ``node.fails_system`` on **every** created node -- slices,
        analysis nodes, terminals, collector, reporter, and the S3 uploader.
        Analysis is a diagnostic side branch: with the default ``False`` a failed
        analysis node does not poison its system in the scheduler's
        ``FailureLedger`` (``scheduler.failures``), so the free-energy nodes it
        observes still run.  The failure is still recorded -- the node stays
        ``FAILED`` and ``launch`` ends with
        :class:`~amberstudio.primitives.PipelineRunError` after the DAG finishes.
        Pass ``True`` to restore the amberstudio default of a failing node
        poisoning its system.
    s3_analysis_url : str, optional
        When given, one
        :class:`~amberscope.worknodes.s3analysis.ScopeS3AnalysisBackup` funnel is
        created and every created analysis node (plus the collector/reporter when
        present) fans into it as a **side branch** -- it is never linked to
        ``leaf``, so it cannot gate anything downstream.  Trajectories are never
        uploaded.  ``None`` -- the default -- creates no node.
    s3_mover : Any, optional
        Pre-built S3 mover injected into the uploader, for tests.  Ignored when
        ``s3_analysis_url`` is ``None``.
    s3_analysis_kwargs : Mapping[str, Any], optional
        Extra keyword arguments forwarded verbatim to
        :func:`~amberscope.worknodes.s3analysis.build_s3_analysis_node`, and from
        there to the uploader class.  This is the seam a re-analysis run uses to pin
        the published group name to the source backup's: ``node_cls``,
        ``unique_hash``, ``date_str`` and ``s3_config`` all travel through here.

        An explicit mapping rather than ``**kwargs``: this function already takes 14
        keyword parameters, and opening it up would make every misspelled one a
        silently-ignored argument to the uploader instead of a ``TypeError`` here.
        Ignored when ``s3_analysis_url`` is ``None``.
    ligands : Sequence[LigandTarget], default ``()``
        Run every ligand-scoped factory -- everything marked
        :func:`~amberscope.injection.spec.per_ligand` -- once per entry, with that
        ligand's selection and its label stamped onto the outputs.  This is the
        dual-topology RBFE case, where one trajectory carries two transforming
        ligands and each wants its own series.

        The default empty tuple builds the graph exactly as it was before this
        parameter existed: same nodes, same wnids, same unlabeled filenames.

        The slice, the ligand-free factories, the collector and the reporter are
        **shared** across ligands; only the ligand-scoped chain and its terminal are
        duplicated.  Prefer this over calling ``inject_analysis`` once per ligand
        with different ``wnid_prefix`` values: that duplicates the trajectory slice
        and the ligand-free analyses, and produces two collectors and two reporters
        whose ``scope-trial-report.html`` collide at ``leaf``.
    results_h5 : {"trajectory", "summary", "off"}, default "trajectory"
        Embed the analysis outputs in the flow's results archive, so the archive alone is enough to
        redraw every analysis figure. For every
        :class:`~amberstudio.worknodes.ResultsH5Archive` that feeds a downstream node (the primary
        archive of each flow built with ``results_h5=True``; ASFE's reweight-analysis archive is a
        side branch and is left alone), one
        :class:`~amberscope.worknodes.resultsh5payload.ScopeResultsH5Payload` is created, fed by the
        analysis nodes whose target is nearest upstream of that archive (plus the collector, when
        all of its parents went to that archive), and edged into the archive. ``"trajectory"``
        embeds every non-opaque output plus the torsion depictions and the ProLIF network, and
        grows with frames x trials; ``"summary"`` embeds only the per-trial reductions, which do
        not. Rendered reports, PNGs and PDBs are never embedded. A target without an archive gets no
        payload, whatever this says.

    Returns
    -------
    InjectionResult
        Created nodes plus the ``{node_id: trial key}`` provenance mapping.

    Raises
    ------
    TypeError
        If ``target`` is neither a ``BaseFlow`` nor a ``Pipeline``.
    ValueError
        If ``states`` is empty while lambda targets were selected, if
        ``wnid_prefix`` is empty, or if two ``ligands`` share a label.
    ImportError
        If ``s3_analysis_url`` is given but boto3 / ``S3Backup`` is unavailable.

    Examples
    --------
    >>> from amberstudio.flows import FlowABFEProduction  # doctest: +SKIP
    >>> flow = FlowABFEProduction(name="abfe", end_trial_complex=2, end_trial_binder=1)  # doctest: +SKIP
    >>> result = inject_analysis(flow, AnalysisSpec.rmsd(), states=("first", "last"))  # doctest: +SKIP
    >>> len(result.created_nodes)  # doctest: +SKIP
    22
    """
    return _inject(
        _GraphWriter(target),
        spec,
        select=select,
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
        results_h5=results_h5,
    )


def _inject(
    writer: "_Writer",
    spec: AnalysisSpec,
    *,
    select: Selector,
    states: Sequence[Union[str, float]],
    collect: bool,
    report: bool,
    wnid_prefix: str,
    skippable: bool,
    link_trajectory: str,
    enforce_env: bool,
    fails_system: bool,
    s3_analysis_url: Optional[str],
    s3_mover: Optional[Any],
    s3_analysis_kwargs: Optional[Mapping[str, Any]],
    ligands: Sequence[LigandTarget],
    results_h5: str,
    archives: Optional[Sequence[BaseWorkNode]] = None,
) -> InjectionResult:
    """The body of :func:`inject_analysis`, over any :class:`_Writer`.

    ``inject_analysis`` writes straight into a flow's DAG or a pipeline; the grafts version
    (:mod:`amberscope.grafts`) records into a ``GraphDraft`` instead and hands in its facet-matched
    ``archives``. Both build the same nodes, because both run this. ``archives=None`` finds them by
    type (every ``ResultsH5Archive`` that feeds a downstream node).
    """
    if not wnid_prefix:
        raise ValueError("`wnid_prefix` must be a non-empty string.")

    _check_unique_labels(ligands, where="`ligands`")

    #: One pass per ligand, or a single ligand-free pass. `[None]` rather than an
    #: empty list so the build loop has exactly one shape: with no ligands it runs
    #: once with `spec.ligand` unset, which is byte-for-byte today's behaviour.
    #:
    #: This is the **call-wide** list. A target carrying its own `TargetNode.ligands`
    #: overrides it -- see `_passes_for`, and `inject_cbfe_analysis` for the case that
    #: needs it: CBFE's `binder_src` and `binder_dst` legs hold *different* single
    #: ligands, and one flat list cannot say so.
    ligand_passes: tuple[Optional[LigandTarget], ...] = tuple(ligands) if ligands else (None,)

    if results_h5 != "off" and results_h5 not in RESULTS_H5_TIERS:
        raise ValueError(f"`results_h5` must be 'off' or one of {RESULTS_H5_TIERS}, got {results_h5!r}.")

    result = InjectionResult()
    result.targets = list(select(writer.dag))

    lambda_targets = [t for t in result.targets if t.kind == "lambda"]
    if lambda_targets and not tuple(states):
        raise ValueError("`states` must not be empty when lambda targets are selected.")

    collector_parents: list[BaseWorkNode] = []

    for target_node in result.targets:
        # A target may carry its own ligand list, overriding the call-wide one. That is
        # what lets ONE call cover all three CBFE legs: `binder_src` and `binder_dst`
        # hold different single ligands, and the alternative -- one call per leg -- is
        # unsound, because `scope_trial_collect` / `scope_trial_report` /
        # `scope_s3_analysis` are fixed ids per `wnid_prefix`. Same prefix and the second
        # call's collector is silently discarded (work nodes hash by id, so networkx
        # keeps the first object) leaving a collector whose provenance covers one leg;
        # different prefixes and you get N reporters whose `scope-trial-report.html`
        # collide at `leaf`. Empty is every pre-CBFE caller, and takes the same branch it
        # always did.
        target_passes = _passes_for(target_node, ligand_passes)

        # Resolve gating once per target: it depends only on the environment, never
        # on the window, and `skipped` is keyed by target id.
        env = target_node.env if enforce_env else None
        factories, gated = spec.factories_for(env)
        derived_factories, gated_derived = spec.derived_factories_for(env)
        terminal_factories, gated_terminals = spec.terminal_factories_for(env)
        for factory, missing in (*gated, *gated_derived, *gated_terminals):
            result.skipped.append((target_node.id, _factory_name(factory), missing))

        # Split by attachment. A target-attached factory reads something the target itself
        # emits and a `ScopeStateSlice` does not forward -- the replica-exchange family
        # reads `Remlog` -- and is per *target*, not per (target, window): one LambdaMDRun
        # writes one remlog no matter how many windows are sliced out of it.
        target_factories = tuple(f for f in factories if is_target_attached(f))
        source_factories = tuple(f for f in factories if not is_target_attached(f))
        target_derived = tuple(f for f in derived_factories if is_target_attached(f))
        source_derived = tuple(f for f in derived_factories if not is_target_attached(f))
        target_terminals = tuple(f for f in terminal_factories if is_target_attached(f))
        source_terminals = tuple(f for f in terminal_factories if not is_target_attached(f))

        # Split again by ligand scope. A factory that reads `ligand_selection` describes
        # *one* ligand and is built once per ligand; one that describes the system --
        # `_protein_rmsd` -- is built once and feeds every ligand's terminal. Without the
        # split, `_protein_rmsd` would run twice and its two unlabeled nodes would emit
        # the same `protein-rmsd` metric, recreating the pooling the label exists to fix.
        ligand_factories = tuple(f for f in source_factories if is_per_ligand(f))
        shared_factories = tuple(f for f in source_factories if not is_per_ligand(f))

        # A fully gated target gets nothing at all -- not even a slice, which would
        # otherwise sit in the graph as a leaf and copy a trajectory for no consumer.
        # Tested against *both* partitions: a REM-only spec has no slice-attached factory
        # and must still be injected, and a target whose only kept factories are
        # target-attached must still get no slice.
        if not factories:
            continue

        # A terminal has nothing to fan in over when its own partition built no heads.
        # Both directions are reachable and both used to discard the node in silence:
        # `AnalysisSpec.rem() | AnalysisSpec.report()` builds the full REM chain and then
        # drops `_report`, and the docs actively encourage that composition. `skipped` is
        # the mechanism the injector already uses to make a missing node visible, so use it
        # rather than leaving the user with a successful injection short of what they asked
        # for (ATTMOS/amberscope#20 review).
        if not target_factories:
            for factory in target_terminals:
                result.skipped.append(
                    (target_node.id, _factory_name(factory), frozenset({"no target-attached factory to fan in over"}))
                )
        if not source_factories:
            for factory in source_terminals:
                result.skipped.append(
                    (target_node.id, _factory_name(factory), frozenset({"no slice-attached factory to fan in over"}))
                )

        # ---- target-attached chain: built once per target, before the window loop.
        if target_factories:
            target_provenance = _window_provenance(target_node, None)
            target_suffix = f"_{target_node.node.id}"
            # `window_label` does not exist out here; a target-attached terminal still
            # needs a filename-safe discriminator, and the target id is the natural one.
            target_spec = replace(spec, window_label=target_suffix.lstrip("_"))
            built_on_target: dict[SpecFactory, BaseWorkNode] = {}
            target_chain: list[BaseWorkNode] = []
            for factory in target_factories:
                node = factory(target_spec, f"{wnid_prefix}_{_factory_name(factory)}{target_suffix}", target_node)
                writer.connect(target_node.node, node)
                built_on_target[factory] = node
                target_chain.append(node)
                result.analysis_nodes.append(node)
                result.provenance[node.id] = dict(target_provenance)
            for factory in target_derived:
                parent = built_on_target.get(derived_parent(factory))  # type: ignore[arg-type]
                if parent is None:
                    continue
                node = factory(target_spec, f"{wnid_prefix}_{_factory_name(factory)}{target_suffix}", target_node)
                writer.connect(parent, node)
                target_chain.append(node)
                result.analysis_nodes.append(node)
                result.provenance[node.id] = dict(target_provenance)
            for factory in target_terminals:
                terminal = factory(target_spec, f"{wnid_prefix}_{_factory_name(factory)}{target_suffix}", target_node)
                for chain_node in target_chain:
                    writer.connect(chain_node, terminal)
                result.analysis_nodes.append(terminal)
                result.provenance[terminal.id] = dict(target_provenance)
                writer.link_to_leaf(terminal)
            # Deliberately NOT added to `collector_parents`: the collector's axis is the MD
            # frame, and these are indexed by exchange attempt. Same exclusion, and the
            # same reason, as the derived contact-frequency tables.

        if not source_factories:
            # Everything this target kept is target-attached, so there is nothing for a
            # slice to feed. Creating one would leave an orphan leaf copying a trajectory.
            continue

        windows: list[Optional[Union[str, float]]]
        windows = list(states) if target_node.kind == "lambda" else [None]

        for window in windows:
            provenance = _window_provenance(target_node, window)

            if target_node.kind == "lambda":
                tag = lambda_tag(window)  # type: ignore[arg-type]
                source: BaseWorkNode = ScopeStateSlice(
                    wnid=f"{wnid_prefix}_slice_{target_node.node.id}_{tag}",
                    state=window,  # type: ignore[arg-type]
                    link_trajectory=link_trajectory,  # type: ignore[arg-type]
                    skippable=False,
                )
                writer.connect(target_node.node, source)
                result.slices.append(source)
                result.provenance[source.id] = dict(provenance)
                suffix = f"_{target_node.node.id}_{tag}"
            else:
                source = target_node.node
                suffix = f"_{target_node.node.id}"

            # Ligand-free chain: built once per (target, window), off `source`. The
            # spec's window label is the ligand-free suffix, so a shared factory's
            # outputs are named exactly as they were before `ligands` existed.
            shared_spec = replace(spec, window_label=suffix.lstrip("_"))

            # `direct_nodes` and `derived_nodes` are kept apart rather than being one
            # accumulating list: the collector takes only the first level, the terminal
            # fan-in takes both. Expressing that as two names instead of as the order
            # of an `extend` keeps it true when these loops are next moved around.
            shared_direct: list[BaseWorkNode] = []
            shared_derived: list[BaseWorkNode] = []
            shared_by_factory: dict[SpecFactory, BaseWorkNode] = {}
            for factory in shared_factories:
                node = factory(shared_spec, f"{wnid_prefix}_{_factory_name(factory)}{suffix}", target_node)
                writer.connect(source, node)
                shared_direct.append(node)
                shared_by_factory[factory] = node
                result.analysis_nodes.append(node)
                result.provenance[node.id] = dict(provenance)

            # One pass per ligand -- or exactly one ligand-free pass when no ligands
            # were given, which reproduces the pre-`ligands` graph node for node,
            # wnid for wnid. All passes hang off the *same* `source`: the slice is per
            # (target, window) and is deliberately not duplicated per ligand.
            for ligand in target_passes:
                ligand_suffix = suffix if ligand is None else f"{suffix}_{ligand.label}"
                window_spec = replace(spec, ligand=ligand, window_label=ligand_suffix.lstrip("_"))

                direct_nodes: list[BaseWorkNode] = []
                derived_nodes: list[BaseWorkNode] = []
                # Seeded with the shared nodes so a per-ligand child of a shared parent
                # still resolves; re-created per ligand so a per-ligand child of a
                # per-ligand parent binds to *its own* ligand's node rather than to
                # whichever ligand was built last.
                node_by_factory: dict[SpecFactory, BaseWorkNode] = dict(shared_by_factory)

                for factory in ligand_factories:
                    node = factory(window_spec, f"{wnid_prefix}_{_factory_name(factory)}{ligand_suffix}", target_node)
                    writer.connect(source, node)
                    direct_nodes.append(node)
                    node_by_factory[factory] = node
                    result.analysis_nodes.append(node)
                    result.provenance[node.id] = dict(provenance)

                # Second level: nodes that consume another node's output rather than the
                # trajectory. They reach the terminal fan-in and `ScopeS3AnalysisBackup`,
                # but not `ScopeTrialCollector`, which excludes the contact-frequency
                # tables on purpose -- they are already reduced over frames and carry no
                # frame axis (see `trialcollect._CSV_TYPES`).
                for factory in source_derived:
                    # A shared derived factory is built on the first pass only; a
                    # per-ligand one on every pass.
                    if not is_per_ligand(factory) and ligand is not target_passes[0]:
                        continue
                    parent_factory = derived_parent(factory)
                    parent = node_by_factory.get(parent_factory)  # type: ignore[arg-type]
                    if parent is None:
                        # `AnalysisSpec.__post_init__` rejects a derived factory whose
                        # parent is absent from `factories`, so this only fires when the
                        # parent was gated out by the environment while the child was not
                        # -- possible only if they carry different `requires` sets. Record
                        # the *parent's* gap: that is the reason this child is missing.
                        missing = missing_capabilities(parent_factory, env) if parent_factory else frozenset()
                        result.skipped.append((target_node.id, _factory_name(factory), missing))
                        continue
                    child_suffix = ligand_suffix if is_per_ligand(factory) else suffix
                    child_spec = window_spec if is_per_ligand(factory) else shared_spec
                    node = factory(child_spec, f"{wnid_prefix}_{_factory_name(factory)}{child_suffix}", target_node)
                    writer.connect(parent, node)
                    (derived_nodes if is_per_ligand(factory) else shared_derived).append(node)
                    result.analysis_nodes.append(node)
                    result.provenance[node.id] = dict(provenance)

                collector_parents.extend(direct_nodes)

                # One terminal per (target, window, ligand). A single terminal fanning
                # in over both ligands would receive two artifacts of each ligand-scoped
                # class, which `BaseScheduler.get_output_from_ancestors` rejects with a
                # RuntimeError before `_run` is entered -- `AnalysisHTMLReport` sets
                # neither `takes_multiple_artifacts` nor `takes_multiple_nodes`.
                for factory in source_terminals:
                    terminal = factory(
                        window_spec, f"{wnid_prefix}_{_factory_name(factory)}{ligand_suffix}", target_node
                    )
                    for chain_node in (*shared_direct, *shared_derived, *direct_nodes, *derived_nodes):
                        writer.connect(chain_node, terminal)
                    result.analysis_nodes.append(terminal)
                    result.provenance[terminal.id] = dict(provenance)
                    writer.link_to_leaf(terminal)

            collector_parents.extend(shared_direct)

    if result.skipped:
        # `result.skipped` is the structured channel; this line is for humans
        # watching a run wonder why one leg has fewer analysis nodes than the other.
        per_target: dict[str, list[str]] = {}
        for target_id, factory_name, _missing in result.skipped:
            per_target.setdefault(target_id, []).append(factory_name)
        summary = "; ".join(f"{target_id}: {', '.join(names)}" for target_id, names in sorted(per_target.items()))
        logger.info(
            f"inject_analysis gated {len(result.skipped)} factories out of "
            f"{len(per_target)} targets by environment capability -- {summary}"
        )

    if collect and collector_parents:
        collector = ScopeTrialCollector(
            wnid=f"{wnid_prefix}_trial_collect",
            provenance={node.id: result.provenance[node.id] for node in collector_parents},
            skippable=skippable,
        )
        for parent in collector_parents:
            writer.connect(parent, collector)
        result.collector = collector

        if report:
            reporter = ScopeTrialReport(wnid=f"{wnid_prefix}_trial_report", skippable=skippable)
            writer.connect(collector, reporter)
            result.reporter = reporter
            writer.link_to_leaf(reporter)
        else:
            writer.link_to_leaf(collector)
    else:
        for node in result.analysis_nodes:
            if writer.dag.out_degree(node) == 0:
                writer.link_to_leaf(node)

    # Side branch: fan every created analysis node into a single uploader, and never
    # link it to ``leaf`` -- an upload failure must not block the analysis outputs.
    s3_analysis_node = build_s3_analysis_node(
        s3_analysis_url,
        wnid=f"{wnid_prefix}_s3_analysis",
        flow_name=wnid_prefix,
        s3_mover=s3_mover,
        **(dict(s3_analysis_kwargs) if s3_analysis_kwargs else {}),
    )
    if s3_analysis_node is not None:
        s3_parents: list[BaseWorkNode] = list(result.analysis_nodes)
        if result.collector is not None:
            s3_parents.append(result.collector)
        if result.reporter is not None:
            s3_parents.append(result.reporter)
        for parent in s3_parents:
            writer.connect(parent, s3_analysis_node)
        result.s3_analysis_node = s3_analysis_node

    if results_h5 != "off":
        _attach_results_h5_payloads(
            writer,
            result,
            archives=archives,
            tier=results_h5,
            wnid_prefix=wnid_prefix,
            attrs={
                "spec_factories": [
                    _factory_name(f) for f in (*spec.factories, *spec.derived_factories, *spec.terminal_factories)
                ],
                "states": [str(state) for state in states],
                "wnid_prefix": wnid_prefix,
            },
        )

    # `fails_system` is a class attribute on `BaseWorkNode` with no constructor kwarg,
    # and is absent from `protected_attrs`, so setting it per instance survives a
    # checkpoint restart. Applied last so it covers every node, the uploader included.
    for created in result.created_nodes:
        created.fails_system = fails_system

    if not nx.is_directed_acyclic_graph(writer.dag):
        raise ValueError("Injection produced a cyclic graph; refusing to return a broken DAG.")

    writer.finalize()

    return result


#: MDAnalysis selection for the *source* ligand of a dual-topology edge.
#:
#: **A resname, not a resid.** ``BaseEdgeBuilder`` renames the two transforming
#: ligands to ``L01`` (src) and ``L02`` (dst) --
#: ``_ROLE_RESNAME_MAP = {"src": "L01", "dst": "L02"}`` in
#: ``amberstudio/src/amberstudio/worknodes/baseedgebuilder.py`` -- so the resname is
#: what amberstudio itself writes into the topology, whereas a positional ``resid``
#: depends on how the complex happened to be assembled.
DUAL_TOPOLOGY_LIGAND1 = "resname L01"

#: MDAnalysis selection for the *destination* ligand of a dual-topology edge.
DUAL_TOPOLOGY_LIGAND2 = "resname L02"

#: Positional labels for the two ligands, stamped onto every output name.
#:
#: Positional rather than descriptive so a re-analysis of an archived edge produces
#: the same node ids -- and therefore the same S3 keys -- as the live run did.
DUAL_TOPOLOGY_LABELS: tuple[str, str] = ("lig1", "lig2")


def dual_topology_ligands(
    ligand1: str = DUAL_TOPOLOGY_LIGAND1,
    ligand2: str = DUAL_TOPOLOGY_LIGAND2,
    labels: tuple[str, str] = DUAL_TOPOLOGY_LABELS,
) -> tuple[LigandTarget, LigandTarget]:
    """Build the two :class:`LigandTarget` objects of a dual-topology edge.

    The single source of truth for what "dual topology" means as a pair of
    selections: :func:`inject_dual_topology_analysis` and ``scopererun``'s
    ``--dual-topology`` flag both go through here, so a live run and a re-analysis
    of that run's backup cannot disagree about which atoms each label names.

    **These are MDAnalysis selections, not Amber masks.** ``FlowRBFEOptProduction``
    places its two transforming ligands at the Amber masks ``:1``/``:2``
    (``_RBFE_MASKS``), but these worknodes select through MDAnalysis.  Passing
    ``":1"`` raises ``ValueError: Ligand selection matched 0 atoms`` at run time,
    not at injection.

    Parameters
    ----------
    ligand1, ligand2 : str
        MDAnalysis selections for the source and destination ligands.  The
        defaults are :data:`DUAL_TOPOLOGY_LIGAND1` / :data:`DUAL_TOPOLOGY_LIGAND2`
        -- the resnames ``BaseEdgeBuilder`` writes, not positional resids.
    labels : tuple[str, str], default ``("lig1", "lig2")``
        Filename and metric-name components.  They appear in every output name and
        in every created work node id, so changing them changes the published S3
        key set.

    Returns
    -------
    tuple[LigandTarget, LigandTarget]
        Ready to hand to ``inject_analysis(..., ligands=...)``.

    Examples
    --------
    >>> [ligand.selection for ligand in dual_topology_ligands()]
    ['resname L01', 'resname L02']
    >>> [ligand.label for ligand in dual_topology_ligands()]
    ['lig1', 'lig2']
    """
    return (
        LigandTarget(label=labels[0], selection=ligand1),
        LigandTarget(label=labels[1], selection=ligand2),
    )


def inject_dual_topology_analysis(
    target: Union[BaseFlow, Pipeline],
    spec: Optional[AnalysisSpec] = None,
    *,
    ligand1: str = DUAL_TOPOLOGY_LIGAND1,
    ligand2: str = DUAL_TOPOLOGY_LIGAND2,
    labels: tuple[str, str] = DUAL_TOPOLOGY_LABELS,
    **kwargs: Any,
) -> InjectionResult:
    """Run every ligand-scoped analysis once per ligand of a dual-topology edge.

    A thin, well-named front for ``inject_analysis(..., ligands=(...))``: the RBFE
    case is two ligands, and spelling that out at the call site every time invites
    building the two :class:`~amberscope.injection.spec.LigandTarget` objects
    slightly differently each run.  The pair itself comes from
    :func:`dual_topology_ligands`, which ``scopererun --dual-topology`` also uses.

    **These are MDAnalysis selections, not Amber masks.**
    ``FlowRBFEOptProduction`` places its two transforming ligands at the Amber masks
    ``:1`` and ``:2`` (``_RBFE_MASKS`` in
    ``amberstudio/src/amberstudio/flows/rbfeoptproduction.py``), but the analysis
    worknodes select through MDAnalysis.  Passing ``":1"`` raises ``ValueError:
    Ligand selection matched 0 atoms`` at run time, not at injection.

    Parameters
    ----------
    target : BaseFlow or Pipeline
        Graph to mutate **in place**.
    spec : AnalysisSpec, optional
        Defaults to ``AnalysisSpec.default() | AnalysisSpec.report()``.  Built on
        call rather than as a default argument so the two presets are not merged
        once at import time.
    ligand1, ligand2 : str
        MDAnalysis selections for the two ligands.  Default to the **resnames**
        ``BaseEdgeBuilder`` writes (``L01``/``L02``); see
        :func:`dual_topology_ligands`.
    labels : tuple[str, str], default ``("lig1", "lig2")``
        Filename and metric-name components.  Positional on purpose: they are part
        of every created node id, so a rerun's keys match the live run's.
    **kwargs
        Forwarded to :func:`inject_analysis` -- ``states``, ``select``, ``collect``,
        ``report``, ``skippable``, and the rest.

    Returns
    -------
    InjectionResult

    Examples
    --------
    >>> from amberstudio.flows import FlowRBFEOptProduction  # doctest: +SKIP
    >>> flow = FlowRBFEOptProduction(name="rbfeopt", heating_restraint_mask=":1-10")  # doctest: +SKIP
    >>> result = inject_dual_topology_analysis(flow)  # doctest: +SKIP
    >>> # -> ligand-rmsd@lig1.dat / ligand-rmsd@lig2.dat per (trial, window)
    >>> # -> metrics "ligand-rmsd@lig1" / "ligand-rmsd@lig2" in ONE trial summary CSV
    >>> # -> one trial report, one "Ligand RMSD" card, one trace per (trial, ligand)
    """
    if spec is None:
        spec = AnalysisSpec.default() | AnalysisSpec.report()
    return inject_analysis(
        target,
        spec,
        ligands=dual_topology_ligands(ligand1, ligand2, labels),
        **kwargs,
    )


def cbfe_leg_scoped(
    select: Selector = production_trials,
    ligands: Sequence[LigandTarget] = (),
) -> Selector:
    """Wrap a selector so each target carries the ligands its **leg** actually holds.

    The whole mechanism behind :func:`inject_cbfe_analysis`, exposed separately
    because a caller with its own selector should be able to reuse it rather than
    reimplement the leg rule.

    Parameters
    ----------
    select : Selector, default :func:`~amberscope.injection.selectors.production_trials`
        The selector to wrap.  Whatever it returns is stamped; nothing is added or
        removed.
    ligands : Sequence[LigandTarget]
        The full dual-topology list.  Fewer than two entries makes this a no-op --
        there is nothing to scope.

    Returns
    -------
    Selector
        A selector whose ``TargetNode``s carry per-leg ``ligands``.

    Raises
    ------
    ValueError
        From :func:`~amberscope.injection.legs.check_leg_ligand_scope`, when a target
        that arrived carrying its **own** ligands holds two of them on a single-ligand
        leg.  Failing at DAG-build time beats failing mid-run with ``Ligand selection
        matched 0 atoms`` once the trajectory has already been sliced.

    Notes
    -----
    A target that already carries ligands keeps them: the wrapped selector is
    presumed to know something this rule does not, and silently overwriting a
    deliberate choice would be worse than either honouring or refusing it.  That is
    also what makes the guard above reachable -- everything :func:`ligands_for_leg`
    produces satisfies it by construction.
    """
    requested = tuple(ligands)

    def _select(dag: "nx.DiGraph") -> list[TargetNode]:
        scoped: list[TargetNode] = []
        for target in select(dag):
            if target.ligands:
                if target.leg is not None:
                    check_leg_ligand_scope((target.leg,), target.ligands)
                scoped.append(target)
                continue
            scoped.append(replace(target, ligands=ligands_for_leg(target.leg, requested)))
        return scoped

    return _select


def inject_cbfe_analysis(
    target: Union[BaseFlow, Pipeline],
    spec: Optional[AnalysisSpec] = None,
    *,
    ligands: Optional[Sequence[LigandTarget]] = None,
    select: Selector = production_trials,
    **kwargs: Any,
) -> InjectionResult:
    """Analyse all three legs of a live CBFE flow, each with the ligands it holds.

    CBFE is **mixed**: the ``complex`` leg is dual-topology and carries both ligands,
    while ``binder_src`` and ``binder_dst`` each hold a single one.
    :func:`inject_dual_topology_analysis` is wrong for it -- one flat list applied to
    every leg builds ``resname L02`` analyses on a ``binder_src`` box, where they
    match zero atoms.

    **One call, not three.**  Splitting the legs across several
    :func:`inject_analysis` calls is unsound, whichever way it is spelled:
    ``scope_trial_collect`` / ``scope_trial_report`` / ``scope_s3_analysis`` are fixed
    ids per ``wnid_prefix``, so the same prefix silently merges every call onto the
    *first* collector -- work nodes hash by id, and networkx keeps the object it
    already stores -- and different prefixes produce N reporters whose
    ``scope-trial-report.html`` collide at ``leaf``.  So the scoping happens *per
    target* instead, via :func:`cbfe_leg_scoped`, and the graph keeps exactly one
    collector, one reporter and one uploader.

    ``scopererun`` solves the same problem the other way, by running one pipeline per
    ligand-coherent partition.  It can: it stages each partition separately.  A live
    flow cannot -- a flow is one graph with one leaf.  The consequence is that a live
    CBFE run publishes **one** ``scope_trial_collect`` spanning all three legs where a
    rerun publishes three, one per sub-prefix; see ``docs/user/injection.md``.

    Parameters
    ----------
    target : BaseFlow or Pipeline
        Graph to mutate **in place**.
    spec : AnalysisSpec, optional
        Defaults to ``AnalysisSpec.default() | AnalysisSpec.report()``.  Built on call
        rather than as a default argument so the two presets are not merged once at
        import time.  **One spec covers all three legs**: ``inject_analysis`` resolves
        ``spec.factories_for(env)`` per target, so the protein-requiring factories
        drop off both binder legs on their own.
    ligands : Sequence[LigandTarget], optional
        Defaults to :func:`dual_topology_ligands`.  Positional: entry 0 is what
        ``binder_src`` holds, entry 1 what ``binder_dst`` holds.
    select : Selector, default :func:`~amberscope.injection.selectors.production_trials`
        Wrapped by :func:`cbfe_leg_scoped` before use.
    **kwargs
        Forwarded to :func:`inject_analysis` -- ``states``, ``collect``, ``report``,
        ``wnid_prefix``, ``skippable``, ``s3_analysis_url``, and the rest.

    Returns
    -------
    InjectionResult

    Examples
    --------
    >>> from amberstudio.flows import FlowCBFEProduction  # doctest: +SKIP
    >>> flow = FlowCBFEProduction(name="cbfe", ...)  # doctest: +SKIP
    >>> result = inject_cbfe_analysis(flow)  # doctest: +SKIP
    >>> # complex    -> ligand-rmsd@lig1 AND @lig2, plus the protein-requiring factories
    >>> # binder_src -> ligand-rmsd@lig1 only, no protein factories
    >>> # binder_dst -> ligand-rmsd@lig2 only, no protein factories
    >>> # ... and exactly one scope_trial_collect / scope_trial_report over all three
    """
    if spec is None:
        spec = AnalysisSpec.default() | AnalysisSpec.report()
    requested = dual_topology_ligands() if ligands is None else tuple(ligands)
    return inject_analysis(
        target,
        spec,
        select=cbfe_leg_scoped(select, requested),
        # Deliberately NOT forwarded as the call-wide list: `TargetNode.ligands` is
        # what carries them now, and passing both would leave an unscoped fallback
        # for any target whose leg did not parse.
        **kwargs,
    )
