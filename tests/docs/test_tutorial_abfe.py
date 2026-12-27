"""Guard for ``docs/user/tutorials/inject-abfe.md``.

Every snippet on that page appears here verbatim, and every number the page quotes
is asserted here.  The page footer names this module; if these counts change, the
page is updated from the new values rather than the other way round.

Builds the DAG and inspects it.  Nothing is launched.
"""

from __future__ import annotations

import networkx as nx

from amberstudio.flows import FlowABFEProduction

from amberscope.injection import AnalysisSpec, inject_analysis, production_trials
from amberscope.worknodes import ScopeStateSlice, ScopeTrialCollector, ScopeTrialReport

from tests._workspace_harness import require_plotly, require_prolif


def _inject():
    """The page's snippet, verbatim."""
    flow = FlowABFEProduction(
        name="abfe",
        end_trial_complex=4,
        end_trial_binder=2,
        heating_restraint_mask=":1-10",
    )
    result = inject_analysis(
        flow,
        AnalysisSpec.default() | AnalysisSpec.report(),
        select=production_trials,
        states=("first", "last"),
    )
    return flow, result


def test_the_tutorial_snippet_builds_the_quoted_graph() -> None:
    """The counts printed in the page's "Inspect the result" section."""
    require_prolif()
    require_plotly()
    flow, result = _inject()

    assert len(result.targets) == 6  # 4 complex + 2 binder production trials
    assert len(result.slices) == 12  # 6 targets x 2 windows
    assert len(result.analysis_nodes) == 76
    assert isinstance(result.collector, ScopeTrialCollector)
    assert isinstance(result.reporter, ScopeTrialReport)
    assert len(result.created_nodes) == 90  # 12 + 76 + collector + reporter

    assert nx.is_directed_acyclic_graph(flow.dag)


def test_the_arithmetic_the_page_walks_through() -> None:
    """``4 x 2 x 9 + 2 x 2 x 1 = 76``: the complex leg keeps all nine factories
    (6 direct + 2 derived + 1 terminal report), the ligand-only binder leg keeps one."""
    require_prolif()
    require_plotly()
    _, result = _inject()

    complex_nodes = [n for n in result.analysis_nodes if "_complex_" in n.id]
    binder_nodes = [n for n in result.analysis_nodes if "_binder_" in n.id]

    assert len(complex_nodes) == 4 * 2 * 9 == 72
    assert len(binder_nodes) == 2 * 2 * 1 == 4
    assert len(complex_nodes) + len(binder_nodes) == 76


def test_environment_gating_leaves_the_binder_leg_only_ligand_rmsd() -> None:
    """The page's env-gating box: no protein in a ligand-in-water box, so every
    factory that needs one is dropped -- and reported, not lost."""
    require_prolif()
    require_plotly()
    _, result = _inject()

    binder_kinds = {n.id.split("_t")[0] for n in result.analysis_nodes if "_binder_" in n.id}
    assert binder_kinds == {"scope_ligand_rmsd"}

    gated = {factory for _target, factory, _missing in result.skipped}
    assert gated == {
        "binding_site_rmsd",
        "contact_barcode",
        "contact_frequency",
        "contacts",
        "hbonds",
        "ligand_pose_rmsd",
        "protein_rmsd",
        "report",
    }
    # Two binder targets x eight gated factories (`skipped` is keyed per target,
    # not per window: gating depends only on the environment).
    assert len(result.skipped) == 2 * 8
    for _target, _factory, missing in result.skipped:
        assert "protein" in missing


def test_every_created_node_is_a_non_fatal_diagnostic() -> None:
    """The page's ``fails_system=False`` box: analysis observes the free-energy run,
    it never aborts it."""
    require_prolif()
    require_plotly()
    _, result = _inject()

    assert all(node.fails_system is False for node in result.created_nodes)


def test_one_analysis_chain_per_target_and_window() -> None:
    """The wiring rule the page states: one slice per ``(target, window)``, and every
    non-terminal analysis node has exactly one predecessor.

    The terminal report is the deliberate exception -- it *fans in* over both wiring
    levels, which is what a terminal factory is for.  It declares neither
    ``takes_multiple_artifacts`` nor ``takes_multiple_nodes``, which works only
    because its predecessors all emit distinct artifact types.
    """
    require_prolif()
    require_plotly()
    flow, result = _inject()

    slices = [n for n in flow.dag.nodes if isinstance(n, ScopeStateSlice)]
    assert len(slices) == 12

    reports = [n for n in result.analysis_nodes if n.id.startswith("scope_report_")]
    assert reports, "the spec includes .report(), so there must be terminals"

    for node in result.analysis_nodes:
        if node in reports:
            assert len(list(flow.dag.predecessors(node))) > 1, node.id
            continue
        assert len(list(flow.dag.predecessors(node))) == 1, node.id
