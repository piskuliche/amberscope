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
        "ligand_pose_rmsd_demo",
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


# --------------------------------------------------------------- environment gating


def test_binder_env_builds_only_ligand_compatible_nodes() -> None:
    """`env="binder"` must gate the spec the same way `inject_analysis` does: the
    ligand-only binder environment keeps only `_ligand_rmsd` out of `.default()`."""
    flow = ScopeMDAnalysisFlow("bindergate", spec=AnalysisSpec.default(), env="binder")

    assert len(flow.analysis_nodes) == 1
    assert flow.analysis_nodes[0].id == "ligand_rmsd_bindergate"
    assert nx.is_directed_acyclic_graph(flow.dag)


def test_complex_env_keeps_every_default_factory() -> None:
    flow = ScopeMDAnalysisFlow("complexgate", spec=AnalysisSpec.default(), env="complex")
    assert len(flow.analysis_nodes) == len(AnalysisSpec.default().factories)


def test_env_none_builds_every_factory_unchanged() -> None:
    flow = ScopeMDAnalysisFlow("nogate", spec=AnalysisSpec.default())
    assert len(flow.analysis_nodes) == len(AnalysisSpec.default().factories)


def test_unknown_env_is_a_passthrough_for_the_flow_too() -> None:
    flow = ScopeMDAnalysisFlow("unknowngate", spec=AnalysisSpec.default(), env="some-future-env")
    assert len(flow.analysis_nodes) == len(AnalysisSpec.default().factories)


def test_fully_gated_spec_builds_no_terminals_either() -> None:
    """A terminal is a fan-in node: with nothing to fan into it would enter the
    graph parentless, so a fully gated spec must build no terminals either."""
    from tests._workspace_harness import require_plotly

    require_plotly()
    spec = AnalysisSpec.binding_site_rmsd() | AnalysisSpec.report()
    flow = ScopeMDAnalysisFlow("gatedterminal", spec=spec, env="binder")

    assert flow.analysis_nodes == []
    assert flow.terminal_nodes == []


def test_fully_gated_flow_still_has_root_and_leaf_in_its_dag() -> None:
    """Regression: a flow that adds no ``root -> ...`` edge must still be a well-formed
    graph.  ``BaseFlow.__init__`` used to rebuild ``dag`` once per dummy node, so the
    ``root`` iteration's graph was discarded and only ``leaf`` survived.  Every flow
    masked it by immediately adding a root edge; env gating made the zero-factory path
    reachable, which left ``root`` out of the DAG and ``leaf`` orphaned."""
    flow = ScopeMDAnalysisFlow("gatedroot", spec=AnalysisSpec.binding_site_rmsd(), env="binder")

    assert flow.analysis_nodes == []
    assert flow.root in flow.dag
    assert flow.leaf in flow.dag
    assert flow.root.id in flow.dag_ids
    assert flow.leaf.id in flow.dag_ids
