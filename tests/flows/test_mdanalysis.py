"""Tests for ``ScopeMDAnalysisFlow`` and the ``with_analysis`` helper."""

from __future__ import annotations

import networkx as nx

from amberstudio.flows import FlowABFEProduction

from amberscope.flows import ScopeMDAnalysisFlow, with_analysis
from amberscope.injection import AnalysisSpec
from amberscope.worknodes import ScopeStateSlice

ABFE_KWARGS = {"heating_restraint_mask": ":1-10"}


def test_flow_wires_one_node_per_factory_off_the_root() -> None:
    flow = ScopeMDAnalysisFlow("demo", spec=AnalysisSpec.rmsd())

    assert sorted(node.id for node in flow.analysis_nodes) == [
        "binding_site_rmsd_demo",
        "ligand_rmsd_demo",
        "protein_rmsd_demo",
    ]
    for node in flow.analysis_nodes:
        assert list(flow.dag.predecessors(node)) == [flow.root]
        assert list(flow.dag.successors(node)) == [flow.leaf]
    assert nx.is_directed_acyclic_graph(flow.dag)


def test_flow_without_terminals_connects_every_node_to_the_leaf() -> None:
    flow = ScopeMDAnalysisFlow("noterm", spec=AnalysisSpec.hbonds())
    assert flow.terminal_nodes == []
    assert set(flow.dag.predecessors(flow.leaf)) == set(flow.analysis_nodes)


def test_flow_default_spec_matches_analysisspec_default() -> None:
    flow = ScopeMDAnalysisFlow("defaults")
    assert flow.spec.factories == AnalysisSpec.default().factories


def test_flow_node_ids_are_namespaced_by_flow_name() -> None:
    flow = ScopeMDAnalysisFlow("abc", spec=AnalysisSpec.rmsd())
    assert all(node.id.endswith("_abc") for node in flow.analysis_nodes)


def test_with_analysis_returns_the_same_flow_instance() -> None:
    flow = FlowABFEProduction(name="abfe", end_trial_complex=1, end_trial_binder=1, **ABFE_KWARGS)
    nodes_before = flow.dag.number_of_nodes()

    returned = with_analysis(flow, AnalysisSpec.rmsd(), states=("last",))

    assert returned is flow
    assert flow.dag.number_of_nodes() > nodes_before
    assert any(isinstance(node, ScopeStateSlice) for node in flow.dag.nodes)
    assert nx.is_directed_acyclic_graph(flow.dag)


def test_with_analysis_uses_the_default_spec_when_none_is_given() -> None:
    flow = FlowABFEProduction(name="abfe2", end_trial_complex=1, end_trial_binder=1, **ABFE_KWARGS)
    with_analysis(flow, states=("last",), collect=False, report=False)
    # 2 targets x 1 window x (1 slice + 5 default factories)
    slices = [node for node in flow.dag.nodes if isinstance(node, ScopeStateSlice)]
    assert len(slices) == 2
