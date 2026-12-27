"""Injecting the replica-exchange family: attachment, gating and the exclusions.

Everything here exercises the one structurally novel thing about this family: its factories
hang off the **target node**, not off a ``ScopeStateSlice``.

Three properties are worth more than the rest, because each is a silent failure if lost:

* :func:`test_rem_nodes_attach_to_the_target_not_a_slice` -- the refined single-predecessor
  invariant.  The *single* part is what keeps the ancestor-collision guard from firing;
  what changes for this family is *which* node the predecessor is.
* :func:`test_a_rem_only_spec_creates_no_state_slice` -- a slice with no consumer sits in
  the graph as a leaf and copies a trajectory for nothing.
* :func:`test_rem_nodes_never_reach_the_trial_collector` -- their axis is the exchange
  attempt, so collecting them would produce meaningless numbers rather than an error.
"""

from __future__ import annotations

import networkx as nx
import pytest

from amberstudio.flows import FlowABFEProduction

from amberscope.injection import AnalysisSpec, attaches_to_target, inject_analysis, is_target_attached
from amberscope.injection.selectors import exchange_trials, production_trials
from amberscope.injection.spec import derives_from
from amberscope.worknodes import ScopeStateSlice
from amberscope.worknodes.rem import ScopeREMReport, ScopeREMWalkerTrajectory

ABFE_KWARGS = {"heating_restraint_mask": ":1-10"}


def _abfe_flow(name: str = "abfe") -> FlowABFEProduction:
    return FlowABFEProduction(name=name, end_trial_complex=4, end_trial_binder=2, **ABFE_KWARGS)


def _enable_exchange(flow: FlowABFEProduction) -> list:
    """Return the production trials, asserting they run with exchange on.

    ``FlowABFEProduction`` already builds its production ``LambdaMDRun`` nodes with
    ``exchange=True``, so the default ABFE flow is exactly the case this family targets.
    Asserted rather than assumed: if that default ever flips, these tests should say so
    rather than silently start covering nothing.
    """
    targets = production_trials(flow.dag)
    assert targets and all(getattr(t.node, "exchange", False) for t in targets)
    return targets


def _disable_exchange(flow: FlowABFEProduction) -> list:
    """Turn exchange off everywhere, for the negative cases."""
    targets = production_trials(flow.dag)
    for target in targets:
        target.node.exchange = False
    return targets


# ------------------------------------------------------------------------ the marker


def test_the_marker_is_identity_preserving() -> None:
    """Same rule as ``requires`` / ``derives_from``.

    ``__or__`` de-duplicates by identity and module-level factories pickle by reference for
    checkpointing, so the marker must be an attribute on the unwrapped function.
    """

    def _factory(spec, wnid, target):  # pragma: no cover - never called
        ...

    assert attaches_to_target(_factory) is _factory
    assert is_target_attached(_factory) is True


def test_a_derived_factory_inherits_its_parents_attachment() -> None:
    """Only the head of a chain is marked; children follow.

    A child hanging off a slice while its parent hangs off the target would be
    unschedulable, so the two can never disagree.
    """

    @attaches_to_target
    def _parent(spec, wnid, target):  # pragma: no cover - never called
        ...

    @derives_from(_parent)
    def _child(spec, wnid, target):  # pragma: no cover - never called
        ...

    assert is_target_attached(_child) is True
    # The marker itself is not set on the child -- only the inherited answer is true.
    assert getattr(_child, "attaches_to_target", False) is False


def test_marking_a_child_but_not_its_parent_is_rejected_at_spec_construction() -> None:
    """Fails where the spec is wrong, not later where nothing gets built."""

    def _parent(spec, wnid, target):  # pragma: no cover - never called
        ...

    @attaches_to_target
    @derives_from(_parent)
    def _child(spec, wnid, target):  # pragma: no cover - never called
        ...

    with pytest.raises(ValueError, match="Mark the head of the chain"):
        AnalysisSpec(factories=(_parent,), derived_factories=(_child,))


# ------------------------------------------------------------------------ the preset


def test_rem_preset_is_one_root_nine_derived_and_a_terminal() -> None:
    spec = AnalysisSpec.rem()
    assert len(spec.factories) == 1
    assert len(spec.derived_factories) == 9
    assert len(spec.terminal_factories) == 1
    assert len(spec) == 11
    assert all(is_target_attached(f) for f in spec.factories + spec.derived_factories)


def test_rem_is_not_in_the_default_preset() -> None:
    """Opt-in on purpose: a default ABFE run already injects 80 nodes.

    REM only applies to exchange-enabled runs, so adding eleven unconditional nodes per
    target would be a large cost for a diagnostic most runs cannot use.
    """
    default = AnalysisSpec.default()
    assert not any(is_target_attached(f) for f in default.factories)
    assert not any(is_target_attached(f) for f in default.derived_factories)
    assert len(default) == 8


def test_rem_composes_with_default_under_or() -> None:
    combined = AnalysisSpec.default() | AnalysisSpec.rem()
    assert len(combined) == 8 + 11
    assert len(combined.factories) == 7  # 6 default + the replay root


def test_rem_factories_carry_no_capability_requirements() -> None:
    """ "The run wrote a remlog" is not a physical component.

    ``ENV_CAPABILITIES`` is a vocabulary of protein/ligand/water, and its contents are
    hard-asserted by the suite. Gating on exchange belongs in a selector instead.
    """
    from amberscope.injection import factory_requirements

    spec = AnalysisSpec.rem()
    for factory in spec.factories + spec.derived_factories + spec.terminal_factories:
        assert factory_requirements(factory) == frozenset(), factory.__name__
    # So no environment gates any of them out.
    for env in ("complex", "binder", "target"):
        kept, skipped = spec.factories_for(env)
        assert len(kept) == 1 and skipped == ()


def test_rem_spec_validates_its_shared_parameters() -> None:
    with pytest.raises(ValueError, match="rem_exchange_interval must be > 0"):
        AnalysisSpec.rem(rem_exchange_interval=0.0)
    with pytest.raises(ValueError, match="rem_blocks must be >= 2"):
        AnalysisSpec.rem(rem_blocks=1)


# ----------------------------------------------------------------------- the wiring


def test_rem_nodes_attach_to_the_target_not_a_slice() -> None:
    """The refined single-predecessor invariant.

    Still exactly one predecessor -- that is what keeps the ancestor-collision guard from
    firing -- but for this family it is the ``LambdaMDRun`` itself, because
    ``ScopeStateSlice`` does not forward ``Remlog``.
    """
    flow = _abfe_flow()
    targets = _enable_exchange(flow)
    target_ids = {target.id for target in targets}

    result = inject_analysis(flow, AnalysisSpec.rem(), select=exchange_trials, collect=False, report=False)

    roots = [n for n in result.analysis_nodes if isinstance(n, ScopeREMWalkerTrajectory)]
    assert len(roots) == len(targets)
    for root in roots:
        predecessors = list(flow.dag.predecessors(root))
        assert len(predecessors) == 1, f"{root.id} has {[p.id for p in predecessors]}"
        assert predecessors[0].id in target_ids
        assert not isinstance(predecessors[0], ScopeStateSlice)


def test_rem_builds_one_chain_per_target_regardless_of_states() -> None:
    """A remlog is per run, so slicing more windows must not duplicate the analysis."""
    counts = []
    for states in (("first",), ("first", "last")):
        flow = _abfe_flow()
        targets = _enable_exchange(flow)
        result = inject_analysis(
            flow, AnalysisSpec.rem(), select=exchange_trials, states=states, collect=False, report=False
        )
        counts.append(len(result.analysis_nodes))
        assert len(result.analysis_nodes) == len(targets) * 11
    assert counts[0] == counts[1], "window count must not change the number of REM nodes"


def test_a_rem_only_spec_creates_no_state_slice() -> None:
    """Nothing slice-attached was kept, so a slice would be an orphan leaf."""
    flow = _abfe_flow()
    _enable_exchange(flow)

    result = inject_analysis(flow, AnalysisSpec.rem(), select=exchange_trials, collect=False, report=False)

    assert result.slices == []
    assert not any(isinstance(node, ScopeStateSlice) for node in flow.dag.nodes)


def test_a_composed_spec_builds_both_chains() -> None:
    """The two partitions coexist: slices for the trajectory work, none for REM."""
    flow = _abfe_flow()
    targets = _enable_exchange(flow)

    result = inject_analysis(
        flow,
        AnalysisSpec.default() | AnalysisSpec.rem(),
        select=exchange_trials,
        states=("first",),
        collect=False,
        report=False,
    )

    assert len(result.slices) == len(targets), "one slice per (target, window) still"
    assert len([n for n in result.analysis_nodes if isinstance(n, ScopeREMWalkerTrajectory)]) == len(targets)


def test_non_exchange_targets_receive_no_rem_nodes() -> None:
    """A ``LambdaMDRun`` without exchange emits no remlog, so its nodes would starve."""
    flow = _abfe_flow()
    _disable_exchange(flow)
    assert exchange_trials(flow.dag) == []

    result = inject_analysis(flow, AnalysisSpec.rem(), select=exchange_trials, collect=False, report=False)
    assert result.analysis_nodes == []
    assert result.slices == []


def test_exchange_trials_selects_only_the_exchanging_targets() -> None:
    flow = _abfe_flow()
    everything = _disable_exchange(flow)
    chosen = everything[:2]
    for target in chosen:
        target.node.exchange = True

    selected = exchange_trials(flow.dag)
    assert {t.id for t in selected} == {t.id for t in chosen}
    assert len(selected) < len(everything)


def test_rem_terminal_fans_in_over_the_target_chain() -> None:
    flow = _abfe_flow()
    targets = _enable_exchange(flow)

    result = inject_analysis(flow, AnalysisSpec.rem(), select=exchange_trials, collect=False, report=False)

    reports = [n for n in result.analysis_nodes if isinstance(n, ScopeREMReport)]
    assert len(reports) == len(targets)
    for report in reports:
        predecessors = list(flow.dag.predecessors(report))
        # The replay root plus its nine derived nodes.
        assert len(predecessors) == 10
        assert flow.leaf in flow.dag.successors(report)


def test_rem_nodes_never_reach_the_trial_collector() -> None:
    """Their axis is the exchange attempt, not the MD frame.

    Same exclusion, and the same reason, as the derived contact-frequency tables.
    """
    flow = _abfe_flow()
    _enable_exchange(flow)

    result = inject_analysis(
        flow,
        AnalysisSpec.default() | AnalysisSpec.rem(),
        select=exchange_trials,
        states=("first",),
        collect=True,
        report=False,
    )

    assert result.collector is not None
    collector_parents = {p.id for p in flow.dag.predecessors(result.collector)}
    rem_ids = {
        node.id
        for node in result.analysis_nodes
        if node.id.startswith("scope_rem_") or isinstance(node, (ScopeREMWalkerTrajectory, ScopeREMReport))
    }
    assert not (collector_parents & rem_ids)
    assert set(result.collector.provenance).isdisjoint(rem_ids)


def test_rem_nodes_reach_the_s3_side_branch() -> None:
    """They are in ``analysis_nodes``, which is what the uploader fans in over."""
    flow = _abfe_flow()
    _enable_exchange(flow)

    result = inject_analysis(
        flow,
        AnalysisSpec.rem(),
        select=exchange_trials,
        collect=False,
        report=False,
        s3_analysis_url="s3://bucket/prefix",
        s3_mover=object(),
    )

    if result.s3_analysis_node is None:  # boto3 absent: the builder returns None
        pytest.skip("S3 support unavailable")
    parents = {p.id for p in flow.dag.predecessors(result.s3_analysis_node)}
    assert {n.id for n in result.analysis_nodes} <= parents
    # Never on the leaf path: an upload failure must not gate the analysis outputs.
    assert flow.leaf not in flow.dag.successors(result.s3_analysis_node)


def test_rem_nodes_default_to_fails_system_false() -> None:
    """Analysis is a diagnostic side branch; it must not abort the free-energy run."""
    flow = _abfe_flow()
    _enable_exchange(flow)

    result = inject_analysis(flow, AnalysisSpec.rem(), select=exchange_trials, collect=False, report=False)

    assert result.created_nodes
    assert all(node.fails_system is False for node in result.created_nodes)


def test_injection_leaves_the_dag_acyclic() -> None:
    flow = _abfe_flow()
    _enable_exchange(flow)
    inject_analysis(flow, AnalysisSpec.default() | AnalysisSpec.rem(), select=exchange_trials, states=("first",))
    assert nx.is_directed_acyclic_graph(flow.dag)


def test_rem_provenance_carries_no_lambda() -> None:
    """A remlog spans the whole ladder, so no single window owns it."""
    flow = _abfe_flow()
    _enable_exchange(flow)

    result = inject_analysis(flow, AnalysisSpec.rem(), select=exchange_trials, collect=False, report=False)

    for node in result.analysis_nodes:
        assert result.provenance[node.id]["lambda"] == ""


def test_an_orphaned_terminal_is_recorded_in_skipped_not_dropped_silently() -> None:
    """`rem() | report()` is a composition the docs encourage, and it used to lose `_report`.

    The REM chain is target-attached, so `source_factories` is empty and the window loop is
    short-circuited -- taking the slice-attached terminal with it. `skipped` is the
    mechanism the injector already uses to make a missing node visible; without an entry the
    user gets a successful injection short of the node they asked for.
    """
    flow = _abfe_flow()
    _enable_exchange(flow)
    complex_only = lambda dag: [t for t in exchange_trials(dag) if t.env == "complex"]  # noqa: E731

    result = inject_analysis(
        flow, AnalysisSpec.rem() | AnalysisSpec.report(), select=complex_only, collect=False, report=False
    )

    names = {name for _, name, _ in result.skipped}
    assert "report" in names, "the dropped slice-attached terminal must be reported"
    reasons = {r for _, name, missing in result.skipped if name == "report" for r in missing}
    assert any("slice-attached" in r for r in reasons)
    # The REM chain itself still built.
    assert any(isinstance(n, ScopeREMWalkerTrajectory) for n in result.analysis_nodes)


def test_a_target_attached_terminal_without_a_target_head_is_also_recorded() -> None:
    """The mirror case: a target-attached terminal with only slice-attached factories."""
    from amberscope.injection.spec import _ligand_rmsd, _rem_report

    flow = _abfe_flow()
    _enable_exchange(flow)
    spec = AnalysisSpec(factories=(_ligand_rmsd,), terminal_factories=(_rem_report,))

    result = inject_analysis(flow, spec, select=exchange_trials, states=("first",), collect=False, report=False)

    reasons = {r for _, name, missing in result.skipped if name == "rem_report" for r in missing}
    assert any("target-attached" in r for r in reasons)


def test_is_target_attached_recurses_through_a_chain() -> None:
    """Guards the single-tuple collapse the spec notes propose as the future direction.

    A grandchild reading only its parent's raw attribute would report False, be partitioned
    into the slice-attached set, and be dropped when its parent turned out to be in the
    target chain.
    """
    from amberscope.injection.spec import derives_from

    @attaches_to_target
    def _root(spec, wnid, target):  # pragma: no cover - never called
        ...

    @derives_from(_root)
    def _child(spec, wnid, target):  # pragma: no cover - never called
        ...

    @derives_from(_child)
    def _grandchild(spec, wnid, target):  # pragma: no cover - never called
        ...

    assert is_target_attached(_child) is True
    assert is_target_attached(_grandchild) is True


def test_exchange_trials_logs_when_it_selects_nothing(caplog) -> None:
    """An empty selection from a renamed attribute is indistinguishable from success."""
    import logging

    flow = _abfe_flow()
    _disable_exchange(flow)
    with caplog.at_level(logging.INFO, logger="amberscope.injection.selectors"):
        assert exchange_trials(flow.dag) == []
    assert any("selected 0 of" in record.message for record in caplog.records)
