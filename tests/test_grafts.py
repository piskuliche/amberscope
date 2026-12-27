"""The grafts version: ``GraftScopeAnalysis`` builds what ``inject_analysis`` builds.

DAG-only. Skipped on an amberstudio without :mod:`amberstudio.grafts` and ``Duty.RESULTS_ARCHIVE``.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, Callable

import networkx as nx
import pytest

grafts = pytest.importorskip("amberstudio.grafts")
if not hasattr(grafts.Duty, "RESULTS_ARCHIVE"):
    pytest.skip("this amberstudio's grafts have no RESULTS_ARCHIVE facet", allow_module_level=True)

from amberstudio.flows import (  # noqa: E402
    FlowABFEProduction,
    FlowASFEProduction,
    FlowCBFEProduction,
    FlowRBFEProduction,
)
from amberstudio.primitives import AttachmentError  # noqa: E402

from amberstudio.grafts import Duty, Facets, Role  # noqa: E402

from amberscope.grafts import (  # noqa: E402
    GraftScopeAnalysis,
    GraftScopeCBFEAnalysis,
    _default_ligands,
    facet_production_trials,
)
from amberscope.injection import (  # noqa: E402
    AnalysisSpec,
    dual_topology_ligands,
    inject_analysis,
    inject_cbfe_analysis,
)
from amberscope.worknodes import ScopeResultsH5Payload  # noqa: E402

RELATIVE = dict(
    heating_restraint_mask=":1-10", start_trial_binder=1, end_trial_binder=1, start_trial_complex=1, end_trial_complex=2
)
SPEC = AnalysisSpec.rmsd() | AnalysisSpec.rem() | AnalysisSpec.report()

CASES: list[Any] = [
    pytest.param(
        lambda: FlowABFEProduction("abfe", heating_restraint_mask=":1", end_trial_complex=2, results_h5=True),
        lambda f: inject_analysis(f, SPEC),
        lambda: GraftScopeAnalysis(SPEC),
        id="abfe",
    ),
    pytest.param(
        lambda: FlowRBFEProduction("rbfe", results_h5=True, **RELATIVE),
        lambda f: inject_analysis(f, SPEC, ligands=dual_topology_ligands()),
        lambda: GraftScopeAnalysis(SPEC, ligands=dual_topology_ligands()),
        id="rbfe-dual-topology",
    ),
    pytest.param(
        lambda: FlowRBFEProduction("rbfe", results_h5=True, **RELATIVE),
        lambda f: inject_analysis(f, SPEC, ligands=dual_topology_ligands()),
        lambda: GraftScopeAnalysis(SPEC),
        id="rbfe-default-ligands",
    ),
    pytest.param(
        lambda: FlowCBFEProduction("cbfe", results_h5=True, **RELATIVE),
        lambda f: inject_cbfe_analysis(f, SPEC),
        lambda: GraftScopeCBFEAnalysis(SPEC),
        id="cbfe",
    ),
    pytest.param(
        lambda: FlowASFEProduction("asfe", heating_restraint_mask=":1", vacuum_leg="both", results_h5=True),
        lambda f: inject_analysis(f, SPEC),
        lambda: GraftScopeAnalysis(SPEC),
        id="asfe-both",
    ),
    pytest.param(
        lambda: FlowABFEProduction("abfe", heating_restraint_mask=":1", end_trial_complex=2),
        lambda f: inject_analysis(f, SPEC),
        lambda: GraftScopeAnalysis(SPEC),
        id="abfe-no-archive",
    ),
]


@pytest.mark.parametrize(("build", "inject", "graft"), CASES)
def test_the_graft_builds_the_same_nodes_and_payload_wiring(
    build: Callable[[], Any], inject: Callable[[Any], Any], graft: Callable[[], GraftScopeAnalysis]
) -> None:
    injected_flow, grafted_flow = build(), build()
    injected = inject(injected_flow)
    g = graft()
    grafted_flow.attach(g)
    assert g.result is not None

    assert sorted(n.id for n in g.result.created_nodes) == sorted(n.id for n in injected.created_nodes)
    assert g.result.skipped == injected.skipped
    assert {k: v for k, v in g.result.provenance.items()} == injected.provenance

    def _payload_wiring(flow: Any, result: Any) -> dict[str, tuple[set[str], set[str]]]:
        return {
            p.id: ({x.id for x in flow.dag.predecessors(p)}, {x.id for x in flow.dag.successors(p)})
            for p in result.payloads
        }

    assert _payload_wiring(grafted_flow, g.result) == _payload_wiring(injected_flow, injected)
    assert nx.is_directed_acyclic_graph(grafted_flow.dag)


@pytest.mark.parametrize(("build", "inject", "graft"), CASES)
def test_only_the_payload_reaches_the_leaf(
    build: Callable[[], Any], inject: Callable[[Any], Any], graft: Callable[[], GraftScopeAnalysis]
) -> None:
    """The sink policy: no created node is edged into ``leaf`` or into any node it did not create
    except a results archive (from the payload)."""
    del inject
    flow = build()
    g = graft()
    flow.attach(g)
    assert g.result is not None
    created = set(g.result.created_nodes)
    for node in created:
        for child in flow.dag.successors(node):
            if child in created:
                continue
            assert isinstance(node, ScopeResultsH5Payload), (node.id, child.id)
            assert child.id.startswith("resultsh5_")
    assert not any(p in created for p in flow.dag.predecessors(flow.leaf))


def test_created_nodes_do_not_fail_the_system() -> None:
    flow = FlowABFEProduction("abfe", heating_restraint_mask=":1", results_h5=True)
    g = GraftScopeAnalysis(SPEC)
    flow.attach(g)
    assert g.result is not None and all(n.fails_system is False for n in g.result.created_nodes)


def test_an_unfaceted_target_is_refused_and_left_untouched() -> None:
    """With no PRODUCTION facet the want fails and nothing is committed."""
    from amberstudio.flows import FlowRSFEProduction

    flow = FlowRSFEProduction(
        "rsfe", heating_restraint_mask=":1,2", start_trial_binder=1, end_trial_binder=1,
        start_trial_vacuum=1, end_trial_vacuum=1,
    )  # fmt: skip
    if flow.select(grafts.Facets(duty=grafts.Duty.PRODUCTION)):
        pytest.skip("RSFE is faceted on this amberstudio")
    edges = set(flow.dag.edges)
    with pytest.raises(AttachmentError):
        flow.attach(GraftScopeAnalysis(SPEC))
    assert set(flow.dag.edges) == edges


def _abfe() -> FlowABFEProduction:
    return FlowABFEProduction("abfe", heating_restraint_mask=":1", end_trial_complex=2, results_h5=True)


def test_a_graft_instance_attaches_once() -> None:
    graft = GraftScopeAnalysis(AnalysisSpec.rmsd())
    _abfe().attach(graft)
    second = _abfe()
    n_nodes = second.dag.number_of_nodes()
    with pytest.raises(AttachmentError, match="already applied"):
        second.attach(graft)
    assert second.dag.number_of_nodes() == n_nodes


def test_a_production_node_the_selector_cannot_parse_is_reported(caplog: pytest.LogCaptureFixture) -> None:
    flow = _abfe()
    production = flow.select(grafts.Facets(duty=grafts.Duty.PRODUCTION))
    stray = next(n for n in flow.dag.nodes if n not in production and n is not flow.leaf and n is not flow.root)
    stray.facets = grafts.Facets(duty=grafts.Duty.PRODUCTION)
    with caplog.at_level("WARNING", logger="amberscope.grafts"):
        graft = GraftScopeAnalysis(AnalysisSpec.rmsd())
        flow.attach(graft)
    assert graft.result is not None and graft.result.targets
    assert any(stray.id in record.getMessage() for record in caplog.records)


def test_an_empty_selection_is_refused() -> None:
    flow = _abfe()
    production = flow.select(grafts.Facets(duty=grafts.Duty.PRODUCTION))
    with pytest.raises(AttachmentError, match="analysable trial"):
        facet_production_trials([n for n in flow.dag.nodes if n not in production][:1])(flow.dag)


def _ligand_selections(result: Any) -> set[str]:
    """The ligand selection of every ligand RMSD node, without its heavy-atom clause."""
    suffix = ") and not name H*"
    return {
        n.selection[1 : -len(suffix)]
        for n in result.created_nodes
        if isinstance(getattr(n, "selection", None), str)
        and n.selection.startswith("(resname")
        and n.selection.endswith(suffix)
    }


def test_an_rbfe_flow_keeps_the_spec_selection_when_ligands_is_empty() -> None:
    flow = FlowRBFEProduction("rbfe", results_h5=True, **RELATIVE)
    g = GraftScopeAnalysis(SPEC, ligands=())
    flow.attach(g)
    assert g.result is not None and _ligand_selections(g.result) == {"resname LIG"}


def test_the_rbfe_default_selects_the_dual_topology_ligands() -> None:
    flow = FlowRBFEProduction("rbfe", results_h5=True, **RELATIVE)
    g = GraftScopeAnalysis(SPEC)
    flow.attach(g)
    assert g.result is not None
    assert _ligand_selections(g.result) == {t.selection for t in dual_topology_ligands()}


def test_cbfe_legs_are_refused_without_ligands() -> None:
    flow = FlowCBFEProduction("cbfe", results_h5=True, **RELATIVE)
    with pytest.raises(AttachmentError, match="GraftScopeCBFEAnalysis"):
        flow.attach(GraftScopeAnalysis(SPEC))


def test_production_with_a_role_on_only_some_nodes_has_no_default_ligands() -> None:
    production = [SimpleNamespace(facets=Facets(duty=Duty.PRODUCTION, role=role)) for role in (Role.BOTH, None)]
    with pytest.raises(AttachmentError, match="only some production nodes carry a role"):
        _default_ligands(production)
