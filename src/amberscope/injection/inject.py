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
(5 factories + 2 derived) and the default ``enforce_env=True``, the complex leg
keeps all 5 factories and both derived nodes while the ligand-only binder leg
keeps just ``ligand_rmsd``, so that is
``4 x 2 x (1 + 5 + 2) + 2 x 2 x (1 + 1) = 72`` new work nodes, plus a collector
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
``fails_system=False``: a failing analysis node must never abort the free-energy run
it is observing.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field, replace
from typing import Any, Callable, Optional, Sequence, Union

import networkx as nx

from amberstudio.pipeline import Pipeline
from amberstudio.flows import BaseFlow
from amberstudio.worknodes import BaseWorkNode

from amberscope.injection.selectors import TargetNode, production_trials
from amberscope.injection.spec import (
    AnalysisSpec,
    SpecFactory,
    derived_parent,
    is_target_attached,
    missing_capabilities,
)
from amberscope.worknodes.s3analysis import build_s3_analysis_node
from amberscope.worknodes.stateslice import ScopeStateSlice, lambda_tag
from amberscope.worknodes.trialcollect import ScopeTrialCollector
from amberscope.worknodes.trialreport import ScopeTrialReport

__all__ = ("InjectionResult", "inject_analysis")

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
        return nodes

    def __len__(self) -> int:
        return len(self.created_nodes)

    def __repr__(self) -> str:
        return (
            f"<InjectionResult targets={len(self.targets)} slices={len(self.slices)} "
            f"analysis={len(self.analysis_nodes)} collector={self.collector is not None} "
            f"reporter={self.reporter is not None}>"
        )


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
        artifacts, in which case it merges the containers instead
        (``schedulers.py:172-186``). Marking ``leaf`` is the correct escape
        hatch rather than a loosening of a real check: ``flow.leaf`` is a
        ``WorkNodeDummy`` whose ``_run`` iterates *all* input artifacts and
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
        Analysis is a diagnostic side branch: the default ``False`` keeps a failed
        analysis node out of the scheduler's ``failed_systems`` set, so it cannot
        abort the free-energy run it is only observing.  Pass ``True`` to restore
        the amberstudio default of a failing node poisoning its system.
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

    Returns
    -------
    InjectionResult
        Created nodes plus the ``{node_id: trial key}`` provenance mapping.

    Raises
    ------
    TypeError
        If ``target`` is neither a ``BaseFlow`` nor a ``Pipeline``.
    ValueError
        If ``states`` is empty while lambda targets were selected, or if
        ``wnid_prefix`` is empty.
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
    if not wnid_prefix:
        raise ValueError("`wnid_prefix` must be a non-empty string.")

    writer = _GraphWriter(target)
    result = InjectionResult()
    result.targets = list(select(writer.dag))

    lambda_targets = [t for t in result.targets if t.kind == "lambda"]
    if lambda_targets and not tuple(states):
        raise ValueError("`states` must not be empty when lambda targets are selected.")

    collector_parents: list[BaseWorkNode] = []

    for target_node in result.targets:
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

            # One terminal per (target, window), all writing for the same sysname, so
            # every factory sees the window it is being built for and can name its
            # output after it. `AnalysisSpec` is frozen; `replace` is the supported
            # way to specialize it, and it is the same channel `ligand_selection` and
            # the block-averaging knobs already travel through.
            window_spec = replace(spec, window_label=suffix.lstrip("_"))

            # `direct_nodes` and `derived_nodes` are kept apart rather than being one
            # accumulating list: the collector takes only the first level, the terminal
            # fan-in takes both. Expressing that as two names instead of as the order
            # of an `extend` keeps it true when these loops are next moved around.
            direct_nodes: list[BaseWorkNode] = []
            derived_nodes: list[BaseWorkNode] = []
            node_by_factory: dict[SpecFactory, BaseWorkNode] = {}
            for factory in source_factories:
                node = factory(window_spec, f"{wnid_prefix}_{_factory_name(factory)}{suffix}", target_node)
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
                node = factory(window_spec, f"{wnid_prefix}_{_factory_name(factory)}{suffix}", target_node)
                writer.connect(parent, node)
                derived_nodes.append(node)
                result.analysis_nodes.append(node)
                result.provenance[node.id] = dict(provenance)

            collector_parents.extend(direct_nodes)

            for factory in source_terminals:
                terminal = factory(window_spec, f"{wnid_prefix}_{_factory_name(factory)}{suffix}", target_node)
                for chain_node in (*direct_nodes, *derived_nodes):
                    writer.connect(chain_node, terminal)
                result.analysis_nodes.append(terminal)
                result.provenance[terminal.id] = dict(provenance)
                writer.link_to_leaf(terminal)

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

    # `fails_system` is a class attribute on `BaseWorkNode` with no constructor kwarg,
    # and is absent from `protected_attrs`, so setting it per instance survives a
    # checkpoint restart. Applied last so it covers every node, the uploader included.
    for created in result.created_nodes:
        created.fails_system = fails_system

    if not nx.is_directed_acyclic_graph(writer.dag):
        raise ValueError("Injection produced a cyclic graph; refusing to return a broken DAG.")

    writer.finalize()

    return result
