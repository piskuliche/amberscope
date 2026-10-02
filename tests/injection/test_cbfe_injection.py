"""Per-leg ligand scoping over a real ``FlowCBFEProduction`` graph.

CBFE is the only mixed topology amberscope handles: the ``complex`` leg carries both
ligands while ``binder_src`` and ``binder_dst`` each hold one.  Everything here is
built against the real flow rather than synthetic work node ids, because the leg is
recoverable *only* from the id ``FlowCBFEProduction`` happens to author -- no work
node stores it -- so a hand-written id would test the regex against itself.

No MD and no S3: the graph is built and inspected, never launched.
"""

from __future__ import annotations

from dataclasses import replace

import networkx as nx
import pytest

from amberstudio.flows.cbfeproduction import FlowCBFEProduction

from amberscope.flows.mdanalysis import with_analysis, with_cbfe_analysis
from amberscope.injection import AnalysisSpec, LigandTarget
from amberscope.injection.inject import cbfe_leg_scoped, dual_topology_ligands, inject_cbfe_analysis
from amberscope.injection.selectors import production_trials
from amberscope.worknodes import ScopeTrialCollector, ScopeTrialReport

CBFE_KWARGS = {"heating_restraint_mask": ":1-10"}
LEGS = ("complex", "binder_src", "binder_dst")

#: A spec with a per-ligand factory on **both** environments (`ligand_rmsd`) and one
#: gated to `complex` only (`protein_rmsd`), so a single injection exercises the
#: ligand axis and the environment axis at once.
SPEC = AnalysisSpec.ligand_rmsd() | AnalysisSpec.protein_rmsd()


def _flow(name: str = "cbfe") -> FlowCBFEProduction:
    return FlowCBFEProduction(name=name, **CBFE_KWARGS)


def _ids_for_leg(result, leg: str, name: str = "cbfe") -> list[str]:
    """Analysis node ids belonging to one leg.

    Matched on ``_{leg}_{flowname}`` rather than on ``leg in id``: ``binder_src``
    contains ``binder``, so a substring test would score every src/dst node as a
    ``binder`` node too.
    """
    return sorted(n.id for n in result.analysis_nodes if f"_{leg}_{name}" in n.id)


@pytest.fixture(scope="module")
def cbfe_dag() -> nx.DiGraph:
    return _flow().dag


# ---------------------------------------------------------------------------
# The flow really does name its legs the way the selector expects
# ---------------------------------------------------------------------------


def test_the_cbfe_flow_authors_all_three_legs_into_its_trial_ids(cbfe_dag: nx.DiGraph) -> None:
    """The premise everything else rests on. If ``FlowCBFEProduction`` ever stops
    putting ``node_system_label`` in the wnid, leg recovery has no source at all and
    this fails first, loudly."""
    legs = {t.leg for t in production_trials(cbfe_dag)}
    assert legs == set(LEGS)


def test_both_binder_legs_gate_as_one_environment(cbfe_dag: nx.DiGraph) -> None:
    """Distinct legs, shared capabilities: a ligand in water either way."""
    by_leg = {t.leg: t.env for t in production_trials(cbfe_dag)}
    assert by_leg["complex"] == "complex"
    assert by_leg["binder_src"] == by_leg["binder_dst"] == "binder"


# ---------------------------------------------------------------------------
# The scoping itself
# ---------------------------------------------------------------------------


def test_each_leg_is_analysed_with_the_ligand_it_actually_holds() -> None:
    """The bug this feature exists for.

    A flat list builds ``resname L02`` analyses on a ``binder_src`` box, which holds
    only ``L01`` -- so they match zero atoms at run time, long after the injection
    that created them looked fine.
    """
    result = inject_cbfe_analysis(_flow(), SPEC)

    src = _ids_for_leg(result, "binder_src")
    dst = _ids_for_leg(result, "binder_dst")
    cpx = _ids_for_leg(result, "complex")

    assert src and dst and cpx
    assert all(i.endswith("_lig1") for i in src), src
    assert all(i.endswith("_lig2") for i in dst), dst
    assert any(i.endswith("_lig1") for i in cpx)
    assert any(i.endswith("_lig2") for i in cpx)


def test_the_flat_list_really_would_have_got_it_wrong() -> None:
    """A negative control, so the assertions above are not vacuous.

    This is exactly ``with_analysis(flow, spec, ligands=dual_topology_ligands())`` --
    the call an operator would reach for today, which nothing refuses.
    """
    flow = with_analysis(_flow(), SPEC, ligands=dual_topology_ligands())
    src = sorted(n.id for n in flow.dag.nodes if "_binder_src_cbfe" in getattr(n, "id", ""))
    assert any(i.endswith("_lig2") for i in src), "the unscoped path should build the impossible node"


def test_environment_gating_still_removes_protein_factories_from_the_binder_legs() -> None:
    """Per-leg ligands must not disturb the env axis: no protein, no protein RMSD."""
    result = inject_cbfe_analysis(_flow(), SPEC)
    for leg in ("binder_src", "binder_dst"):
        assert not [i for i in _ids_for_leg(result, leg) if "protein_rmsd" in i]
    assert [i for i in _ids_for_leg(result, "complex") if "protein_rmsd" in i]


def test_one_collector_and_one_reporter_span_all_three_legs() -> None:
    """The reason this is one ``inject_analysis`` call and not three.

    Three calls sharing a ``wnid_prefix`` would silently merge onto the first
    collector -- work nodes hash by id, so networkx keeps the object it already
    stores -- and three prefixes would give three reporters whose
    ``scope-trial-report.html`` collide at ``leaf``.
    """
    flow = _flow()
    result = inject_cbfe_analysis(flow, SPEC)

    collectors = [n for n in flow.dag.nodes if isinstance(n, ScopeTrialCollector)]
    reporters = [n for n in flow.dag.nodes if isinstance(n, ScopeTrialReport)]
    assert len(collectors) == 1
    assert len(reporters) == 1
    assert result.collector is collectors[0]

    ids = [n.id for n in flow.dag.nodes]
    assert len(set(ids)) == len(ids), "duplicate work node id in the DAG"


def test_the_collector_sees_every_leg() -> None:
    """A collector whose provenance covered one leg is the silent-merge failure."""
    result = inject_cbfe_analysis(_flow(), SPEC)
    assert result.collector is not None
    covered = {leg for leg in LEGS for node_id in result.collector.provenance if f"_{leg}_cbfe" in node_id}
    assert covered == set(LEGS)


def test_a_custom_ligand_pair_is_scoped_positionally() -> None:
    """Entry 0 is what ``binder_src`` holds; the labels are not consulted."""
    pair = (
        LigandTarget(label="from", selection="resname AAA"),
        LigandTarget(label="to", selection="resname BBB"),
    )
    result = inject_cbfe_analysis(_flow(), SPEC, ligands=pair)
    assert all(i.endswith("_from") for i in _ids_for_leg(result, "binder_src"))
    assert all(i.endswith("_to") for i in _ids_for_leg(result, "binder_dst"))


def test_a_single_ligand_is_left_alone_on_every_leg() -> None:
    """Nothing to scope: one ligand on a single-ligand leg is the right request.

    Asserted as "no lig2 anywhere" rather than "everything ends in _lig1": the
    complex leg also builds `protein_rmsd`, which is not per-ligand and carries no
    label at all.
    """
    only = (LigandTarget(label="lig1", selection="resname L01"),)
    result = inject_cbfe_analysis(_flow(), SPEC, ligands=only)
    for leg in LEGS:
        ids = _ids_for_leg(result, leg)
        assert ids
        assert any(i.endswith("_lig1") for i in ids), (leg, ids)
        assert not [i for i in ids if i.endswith("_lig2")], (leg, ids)


def test_with_cbfe_analysis_returns_the_same_flow() -> None:
    flow = _flow()
    assert with_cbfe_analysis(flow, SPEC) is flow
    assert [n for n in flow.dag.nodes if isinstance(n, ScopeTrialCollector)]


# ---------------------------------------------------------------------------
# cbfe_leg_scoped on its own
# ---------------------------------------------------------------------------


def test_cbfe_leg_scoped_stamps_without_adding_or_dropping_targets(cbfe_dag: nx.DiGraph) -> None:
    plain = production_trials(cbfe_dag)
    scoped = cbfe_leg_scoped(ligands=dual_topology_ligands())(cbfe_dag)
    assert [t.id for t in scoped] == [t.id for t in plain]
    by_leg = {t.leg: tuple(lig.label for lig in t.ligands) for t in scoped}
    assert by_leg == {
        "complex": ("lig1", "lig2"),
        "binder_src": ("lig1",),
        "binder_dst": ("lig2",),
    }


def test_cbfe_leg_scoped_is_a_no_op_below_two_ligands(cbfe_dag: nx.DiGraph) -> None:
    scoped = cbfe_leg_scoped(ligands=())(cbfe_dag)
    assert all(t.ligands == () for t in scoped)


def test_a_selector_returning_two_ligands_on_a_single_ligand_leg_is_refused(
    cbfe_dag: nx.DiGraph,
) -> None:
    """Unreachable through ``ligands_for_leg``, checked anyway.

    Reachable only through a selector that stamps its own ligands -- everything
    ``ligands_for_leg`` produces satisfies the rule by construction. Failing here
    beats failing mid-run with ``Ligand selection matched 0 atoms`` after the
    trajectory has been sliced.
    """

    def _bad(dag: nx.DiGraph):
        return [replace(t, leg="binder_src", ligands=dual_topology_ligands()) for t in production_trials(dag)]

    with pytest.raises(ValueError, match="single-ligand leg"):
        cbfe_leg_scoped(_bad, dual_topology_ligands())(cbfe_dag)


def test_a_selector_that_stamps_its_own_ligands_is_left_alone(cbfe_dag: nx.DiGraph) -> None:
    """A deliberate per-target choice is honoured, not silently overwritten."""
    mine = (LigandTarget(label="mine", selection="resname ZZZ"),)

    def _stamped(dag: nx.DiGraph):
        return [replace(t, ligands=mine) for t in production_trials(dag)]

    scoped = cbfe_leg_scoped(_stamped, dual_topology_ligands())(cbfe_dag)
    assert {tuple(lig.label for lig in t.ligands) for t in scoped} == {("mine",)}


def test_cbfe_results_h5_does_not_change_the_injected_graph() -> None:
    """amberstudio's ``results_h5`` node is fed by ``xml``/``mbar`` and feeds ``leaf``;
    CBFE injection must build the same nodes with it on and leave its edges alone."""
    from tests._results_h5 import assert_results_h5_is_neutral, require_results_h5

    require_results_h5(FlowCBFEProduction)
    assert_results_h5_is_neutral(
        lambda results_h5: FlowCBFEProduction(name="cbfe", results_h5=results_h5, **CBFE_KWARGS),
        inject_cbfe_analysis,
        "cbfe",
    )
