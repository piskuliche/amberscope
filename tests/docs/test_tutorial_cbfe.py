"""Guard for ``docs/user/tutorials/inject-cbfe.md``.

CBFE is the mixed topology: the ``complex`` leg carries both ligands while
``binder_src`` and ``binder_dst`` each hold exactly one.  The page's snippets, node
counts and its negative control are pinned here.  The page footer names this module.

Built against the **real** ``FlowCBFEProduction`` graph, following
``tests/injection/test_cbfe_injection.py``: the leg is recoverable only from the id
that flow authors, so a hand-written id would test the regex against itself.
Nothing is launched.
"""

from __future__ import annotations

import networkx as nx

from amberstudio.flows.cbfeproduction import FlowCBFEProduction

from amberscope.flows.mdanalysis import with_analysis, with_cbfe_analysis
from amberscope.injection import AnalysisSpec, env_for_leg, ligands_for_leg
from amberscope.injection.inject import dual_topology_ligands, inject_cbfe_analysis
from amberscope.injection.selectors import production_trials
from amberscope.worknodes import ScopeTrialCollector, ScopeTrialReport

from tests._workspace_harness import require_plotly, require_prolif

LEGS = ("complex", "binder_src", "binder_dst")


def _flow(name: str = "cbfe") -> FlowCBFEProduction:
    """The page's flow, verbatim."""
    return FlowCBFEProduction(name=name, heating_restraint_mask=":1-10")


def _ids_for_leg(result, leg: str, name: str = "cbfe") -> list[str]:
    """Analysis node ids for one leg.

    Matched on ``_{leg}_{flowname}``, never with ``leg in id``: ``binder_src``
    contains ``binder``, so a substring test would count every src/dst node twice.
    """
    return sorted(n.id for n in result.analysis_nodes if f"_{leg}_{name}" in n.id)


def test_three_legs_two_environments() -> None:
    """The page's opening paragraph, asserted."""
    dag = _flow().dag
    by_leg = {t.leg: t.env for t in production_trials(dag)}

    assert set(by_leg) == set(LEGS)
    assert by_leg["complex"] == "complex"
    assert by_leg["binder_src"] == by_leg["binder_dst"] == "binder"

    assert env_for_leg("binder_src") == env_for_leg("binder_dst") == "binder"
    assert env_for_leg("complex") == "complex"

    ligand1, ligand2 = dual_topology_ligands()
    assert ligands_for_leg("complex", (ligand1, ligand2)) == (ligand1, ligand2)
    assert ligands_for_leg("binder_src", (ligand1, ligand2)) == (ligand1,)
    assert ligands_for_leg("binder_dst", (ligand1, ligand2)) == (ligand2,)


def test_the_tutorial_snippet_builds_the_quoted_graph() -> None:
    """The counts the page prints."""
    require_prolif()
    require_plotly()
    flow = _flow()

    result = inject_cbfe_analysis(flow, AnalysisSpec.default() | AnalysisSpec.report())

    assert nx.is_directed_acyclic_graph(flow.dag)
    assert len(result.targets) == 8  # 4 complex + 2 binder_src + 2 binder_dst
    assert len(result.slices) == 16  # 8 targets x 2 windows
    assert len(result.analysis_nodes) == 128
    assert len(result.created_nodes) == 146  # 16 + 128 + collector + reporter


def test_each_leg_is_analysed_with_the_ligand_it_actually_holds() -> None:
    """The reason ``inject_cbfe_analysis`` exists."""
    require_prolif()
    require_plotly()

    result = inject_cbfe_analysis(_flow(), AnalysisSpec.default() | AnalysisSpec.report())

    src = _ids_for_leg(result, "binder_src")
    dst = _ids_for_leg(result, "binder_dst")
    cpx = _ids_for_leg(result, "complex")

    assert len(src) == 4 and len(dst) == 4 and len(cpx) == 120
    assert all(i.endswith("_lig1") for i in src), src
    assert all(i.endswith("_lig2") for i in dst), dst
    assert any(i.endswith("_lig1") for i in cpx)
    assert any(i.endswith("_lig2") for i in cpx)


def test_the_flat_ligand_list_really_would_have_built_the_impossible_node() -> None:
    """The page's negative control, so its positive claims are not vacuous.

    ``with_analysis(flow, spec, ligands=dual_topology_ligands())`` is the call an
    operator would reach for, and nothing refuses it: it builds a ``resname L02``
    analysis on a ``binder_src`` box that holds only ``L01``, which matches zero
    atoms at run time.
    """
    require_prolif()
    require_plotly()

    flow = with_analysis(_flow(), AnalysisSpec.ligand_rmsd(), ligands=dual_topology_ligands())
    src = sorted(n.id for n in flow.dag.nodes if "_binder_src_cbfe" in getattr(n, "id", ""))

    assert any(i.endswith("_lig2") for i in src), src


def test_environment_gating_still_applies_on_top_of_leg_scoping() -> None:
    """Two independent axes: which ligand a leg holds, and what the leg physically
    contains.  A binder box has no protein, so every protein factory goes."""
    require_prolif()
    require_plotly()

    result = inject_cbfe_analysis(_flow(), AnalysisSpec.default() | AnalysisSpec.report())

    for leg in ("binder_src", "binder_dst"):
        kinds = {i.split("_t")[0] for i in _ids_for_leg(result, leg)}
        assert kinds == {"scope_ligand_rmsd"}, (leg, kinds)

    assert [i for i in _ids_for_leg(result, "complex") if "protein_rmsd" in i]


def test_one_collector_and_one_reporter_span_all_three_legs() -> None:
    """The page's "why one call, not three" box."""
    require_prolif()
    require_plotly()
    flow = _flow()

    result = inject_cbfe_analysis(flow, AnalysisSpec.default() | AnalysisSpec.report())

    assert isinstance(result.collector, ScopeTrialCollector)
    assert isinstance(result.reporter, ScopeTrialReport)
    assert len([n for n in flow.dag.nodes if isinstance(n, ScopeTrialCollector)]) == 1
    assert len([n for n in flow.dag.nodes if isinstance(n, ScopeTrialReport)]) == 1


def test_with_cbfe_analysis_is_the_fluent_form_of_the_same_call() -> None:
    """The page offers both; they must build the same graph."""
    require_prolif()
    require_plotly()
    spec = AnalysisSpec.ligand_rmsd() | AnalysisSpec.protein_rmsd()

    fluent = with_cbfe_analysis(_flow(), spec)
    explicit_flow = _flow()
    explicit = inject_cbfe_analysis(explicit_flow, spec)

    fluent_ids = sorted(getattr(n, "id", "") for n in fluent.dag.nodes)
    explicit_ids = sorted(getattr(n, "id", "") for n in explicit_flow.dag.nodes)
    assert fluent_ids == explicit_ids
    assert explicit.analysis_nodes
