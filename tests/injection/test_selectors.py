"""Selector tests against a real ``FlowABFEProduction`` graph."""

from __future__ import annotations

import inspect

import networkx as nx
import pytest

from amberstudio.flows import FlowABFEProduction
from amberstudio.worknodes import BaseWorkNode
from amberstudio.worknodes.mdalchemical import BaseLambdaMDWorkNode, LambdaMDRun

from amberscope.injection.selectors import (
    TRIAL_WNID_RE,
    TargetNode,
    parse_trial_leg,
    parse_trial_wnid,
    production_trials,
    select_lambda_nodes,
    select_md_nodes,
)

ABFE_KWARGS = {"heating_restraint_mask": ":1-10"}


@pytest.fixture(scope="module")
def abfe_dag() -> nx.DiGraph:
    flow = FlowABFEProduction(
        name="abfe",
        end_trial_complex=4,
        end_trial_binder=2,
        **ABFE_KWARGS,
    )
    return flow.dag


@pytest.mark.parametrize(
    "node_id, expected",
    [
        ("t3_complex_abfe", (3, "complex", "abfe")),
        ("t1_binder_abfe", (1, "binder", "abfe")),
        ("t12_target_my_flow", (12, "target", "my_flow")),
        ("t2_vacuum_asfe", (2, "vacuum", "asfe")),
        ("vacuumreweight_t1_asfe", (None, None, None)),
        ("opt_binder_abfe", (None, None, None)),
        ("equil2complex1_abfe", (None, None, None)),
        ("heatbinder2_abfe", (None, None, None)),
        ("t1_solvent_abfe", (None, None, None)),
        ("", (None, None, None)),
    ],
)
def test_parse_trial_wnid(node_id: str, expected: tuple) -> None:
    assert parse_trial_wnid(node_id) == expected


def test_production_trials_returns_one_target_per_trial(abfe_dag: nx.DiGraph) -> None:
    targets = production_trials(abfe_dag)
    assert len(targets) == 6
    assert sorted((t.env, t.trial) for t in targets) == [
        ("binder", 1),
        ("binder", 2),
        ("complex", 1),
        ("complex", 2),
        ("complex", 3),
        ("complex", 4),
    ]


def test_production_trials_reads_trial_off_the_instance(abfe_dag: nx.DiGraph) -> None:
    for target in production_trials(abfe_dag):
        assert isinstance(target.node, LambdaMDRun)
        # `trial` comes from the live LambdaMDRun instance, not the wnid regex.
        assert target.trial == target.node.trial
        assert target.stage == target.node.stage
        assert target.reverse is bool(target.node.reverse)
        assert target.kind == "lambda"


def test_production_trials_excludes_equilibration_lambda_nodes(abfe_dag: nx.DiGraph) -> None:
    production_ids = {t.node.id for t in production_trials(abfe_dag)}
    all_lambda_ids = {t.node.id for t in select_lambda_nodes(abfe_dag)}
    excluded = all_lambda_ids - production_ids
    assert excluded, "expected heat/equil LambdaMDRun nodes to exist"
    assert all(node_id.startswith(("heat", "equil")) for node_id in excluded)


def test_production_trials_filters_by_env(abfe_dag: nx.DiGraph) -> None:
    assert [t.trial for t in production_trials(abfe_dag, env="binder")] == [1, 2]
    assert [t.trial for t in production_trials(abfe_dag, env="complex")] == [1, 2, 3, 4]
    assert production_trials(abfe_dag, env="target") == []


def test_production_trials_filters_by_stage(abfe_dag: nx.DiGraph) -> None:
    assert len(production_trials(abfe_dag, stage="vdw")) == 6
    assert production_trials(abfe_dag, stage="not-a-stage") == []


def test_select_lambda_nodes_base_widens_the_selection(abfe_dag: nx.DiGraph) -> None:
    narrow = select_lambda_nodes(abfe_dag, base=LambdaMDRun)
    wide = select_lambda_nodes(abfe_dag, base=BaseLambdaMDWorkNode)
    assert {t.node.id for t in narrow} < {t.node.id for t in wide}


def test_select_lambda_nodes_rejects_a_non_lambda_base(abfe_dag: nx.DiGraph) -> None:
    with pytest.raises(TypeError, match="BaseLambdaMDWorkNode subclass"):
        select_lambda_nodes(abfe_dag, base=BaseWorkNode)


def test_select_md_nodes_finds_the_free_md_runs(abfe_dag: nx.DiGraph) -> None:
    targets = select_md_nodes(abfe_dag)
    assert targets, "FlowABFEProduction wires one free MDRun per trial"
    assert all(t.kind == "md" for t in targets)
    assert all(t.node.id.startswith("free") for t in targets)


def test_include_and_exclude_globs(abfe_dag: nx.DiGraph) -> None:
    included = select_lambda_nodes(abfe_dag, include=["t*_complex_*"])
    assert {t.node.id for t in included} == {f"t{n}_complex_abfe" for n in range(1, 5)}

    excluded = select_lambda_nodes(abfe_dag, include=["t*_*_abfe"], exclude=["t*_binder_*"])
    assert all("binder" not in t.node.id for t in excluded)


def test_selectors_are_deterministically_ordered(abfe_dag: nx.DiGraph) -> None:
    ids = [t.node.id for t in production_trials(abfe_dag)]
    assert ids == sorted(ids)


def test_target_node_helpers(abfe_dag: nx.DiGraph) -> None:
    target = production_trials(abfe_dag, env="complex")[0]
    assert isinstance(target, TargetNode)
    assert target.id == target.node.id
    assert target.key() == {"env": "complex", "trial": 1, "stage": target.stage, "reverse": False}
    assert target.tag() == f"t1_complex_{target.stage}"


def test_production_trials_falls_back_to_the_wnid_regex_when_instance_attrs_are_absent(
    abfe_dag: nx.DiGraph,
) -> None:
    """``LambdaMDRun`` always sets ``trial``/``stage``/``reverse`` in ``__init__``, so
    the wnid-regex fallback in ``_describe`` never fires against a real flow. Strip
    those attributes off a live production node to force the fallback path and prove
    it recovers ``trial``/``env`` from the ``t{n}_{env}_{flow}`` id -- while ``stage``,
    which the regex cannot recover, degrades to ``None``.
    """
    target_before = production_trials(abfe_dag, env="complex")[0]
    node = target_before.node
    assert node.id.startswith("t1_complex_")

    original = {"trial": node.trial, "stage": node.stage, "reverse": node.reverse}
    try:
        del node.trial
        del node.stage
        del node.reverse
        [target_after] = [t for t in production_trials(abfe_dag, env=None) if t.node is node]

        # Recovered from the wnid regex.
        assert target_after.trial == 1
        assert target_after.env == "complex"
        # The regex has no stage group; only the live instance carried it.
        assert target_after.stage is None
        assert target_after.reverse is False
    finally:
        node.trial = original["trial"]
        node.stage = original["stage"]
        node.reverse = original["reverse"]


def test_production_trials_prefers_instance_attrs_over_the_wnid_regex(abfe_dag: nx.DiGraph) -> None:
    """When both are available, the live instance wins over the id-derived guess."""
    target = production_trials(abfe_dag, env="complex")[0]
    node = target.node
    original_trial = node.trial
    try:
        node.trial = 999
        [refreshed] = [t for t in production_trials(abfe_dag, env=None) if t.node is node]
        assert refreshed.trial == 999
    finally:
        node.trial = original_trial


# ---------------------------------------------------------------------------
# Leg recovery (CBFE)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("node_id", "leg"),
    [
        ("t1_complex_cbfeproduction", "complex"),
        ("t1_binder_src_cbfeproduction", "binder_src"),
        ("t1_binder_dst_cbfeproduction", "binder_dst"),
        ("t3_complex_abfe", "complex"),
        ("t1_binder_abfe", "binder"),
        ("t12_target_my_flow", "target"),
        ("equil2complex1_abfe", None),
        ("t1_solvent_abfe", None),
        ("", None),
    ],
)
def test_parse_trial_leg_keeps_the_binder_legs_distinct(node_id: str, leg) -> None:
    """``env`` cannot express this: both CBFE binder legs gate as plain ``binder``.

    The leg is the only thing that says *which* ligand is physically in the box, and
    no work node stores it -- ``node_system_label`` reaches the wnid f-string and
    nothing else -- so this regex is the sole source.
    """
    assert parse_trial_leg(node_id) == leg


@pytest.mark.parametrize("leg", ["binder_src", "binder_dst"])
def test_a_cbfe_binder_leg_still_parses_as_the_binder_environment(leg: str) -> None:
    """Gating must not change: a ligand in water is a ligand in water."""
    trial, env, flow = parse_trial_wnid(f"t1_{leg}_cbfeproduction")
    assert (trial, env) == (1, "binder")
    assert flow == "cbfeproduction"


def test_the_flow_name_of_a_cbfe_binder_leg_is_no_longer_truncated() -> None:
    """Regression: the alternation used to match ``binder`` first.

    ``t1_binder_src_cbfeproduction`` then yielded flow ``"src_cbfeproduction"`` --
    the leg's own suffix eaten into the flow name. Longest-first ordering in
    ``KNOWN_LEGS`` is what fixes it, and Python's ``|`` being first-match rather than
    longest-match is why the ordering is load-bearing rather than cosmetic.
    """
    assert parse_trial_wnid("t1_binder_src_cbfeproduction")[2] == "cbfeproduction"
    assert parse_trial_wnid("t1_binder_dst_cbfeproduction")[2] == "cbfeproduction"


def test_targets_carry_their_leg_and_no_ligands_by_default(abfe_dag: nx.DiGraph) -> None:
    """The default must stay empty: an empty ``ligands`` is what makes every
    pre-CBFE caller take exactly the branch it always took."""
    targets = production_trials(abfe_dag)
    assert targets
    assert all(target.ligands == () for target in targets)
    assert {target.leg for target in targets} == {"complex", "binder"}


# ------------------------------------------------------------ ASFE / RSFE / replays


def _asfe_flow(vacuum_leg: str):
    from amberstudio.flows import FlowASFEProduction

    kwargs = dict(name="asfe", vacuum_leg=vacuum_leg, start_trial_binder=1, end_trial_binder=2, **ABFE_KWARGS)
    if vacuum_leg != "reweight":
        kwargs.update(start_trial_vacuum=1, end_trial_vacuum=2)
    return FlowASFEProduction(**kwargs)


@pytest.mark.parametrize("vacuum_leg", ["md", "both"])
def test_asfe_vacuum_md_trials_are_production_targets(vacuum_leg: str) -> None:
    """``t{n}_vacuum_<name>`` is real sampling: selected, as the ligand-only ``vacuum`` env."""
    targets = production_trials(_asfe_flow(vacuum_leg).dag)
    assert sorted((t.id, t.env, t.leg, t.trial) for t in targets) == [
        ("t1_binder_asfe", "binder", "binder", 1),
        ("t1_vacuum_asfe", "vacuum", "vacuum", 1),
        ("t2_binder_asfe", "binder", "binder", 2),
        ("t2_vacuum_asfe", "vacuum", "vacuum", 2),
    ]


@pytest.mark.parametrize("vacuum_leg", ["reweight", "both"])
def test_reweight_replays_are_never_production_targets(vacuum_leg: str) -> None:
    """amberstudio #140: a ``LambdaMDRun(reweight=True)`` replays another trial's frames."""
    dag = _asfe_flow(vacuum_leg).dag
    replays = [n for n in dag.nodes if isinstance(n, LambdaMDRun) and n.reweight]
    assert replays, "expected vacuumreweight replay nodes"
    selected = {t.id for t in production_trials(dag)}
    assert not selected & {n.id for n in replays}
    if vacuum_leg == "reweight":
        assert selected == {"t1_binder_asfe", "t2_binder_asfe"}


def test_a_reweight_node_is_skipped_even_with_a_production_id() -> None:
    """The gate is the instance attribute, not the id: a replay that happens to be named
    like a trial is still not sampling."""
    replay = LambdaMDRun(wnid="t1_binder_replay", reweight=True, mdin_template="ti_exch_mbar")
    sampler = LambdaMDRun(wnid="t1_binder_sampler", mdin_template="ti_exch_mbar")
    dag = nx.DiGraph()
    dag.add_nodes_from([replay, sampler])
    assert [t.id for t in production_trials(dag)] == ["t1_binder_sampler"]


def test_rsfe_vacuum_trials_are_production_targets() -> None:
    from amberstudio.flows import FlowRSFEProduction

    flow = FlowRSFEProduction(
        name="rsfe",
        vacuum_leg="both",
        start_trial_binder=1,
        end_trial_binder=1,
        start_trial_vacuum=1,
        end_trial_vacuum=1,
        **ABFE_KWARGS,
    )
    assert sorted((t.id, t.env) for t in production_trials(flow.dag)) == [
        ("t1_binder_rsfe", "binder"),
        ("t1_vacuum_rsfe", "vacuum"),
    ]


def test_derived_solvation_has_no_production_targets() -> None:
    """Every LambdaMDRun of ``FlowDerivedSolvation`` is a replay."""
    from amberstudio.flows import FlowDerivedSolvation

    flow = FlowDerivedSolvation("dsolv", source="abfe")
    assert any(isinstance(n, LambdaMDRun) and n.reweight for n in flow.dag.nodes)
    assert production_trials(flow.dag) == []


@pytest.mark.parametrize("optimize_schedule", [False, True])
def test_cbfe_production_trials_cover_every_leg(optimize_schedule: bool) -> None:
    from amberstudio.flows import FlowCBFEProduction

    kwargs: dict = dict(name="cbfe", optimize_schedule=optimize_schedule, **ABFE_KWARGS)
    if optimize_schedule:
        # Short burn-in settings, where this amberstudio still takes them as flat kwargs (the
        # grafts line moved them into per-stage MD overrides; its defaults build the same ids).
        accepted = inspect.signature(FlowCBFEProduction).parameters
        flat = dict(
            optimize_nstlim_binder=100,
            optimize_nstlim_complex=100,
            optimize_numexchg_binder=1250,
            optimize_numexchg_complex=1250,
        )
        kwargs.update({key: value for key, value in flat.items() if key in accepted})
    flow = FlowCBFEProduction(**kwargs)
    targets = production_trials(flow.dag)
    assert {t.leg for t in targets} == {"complex", "binder_src", "binder_dst"}
    assert all(TRIAL_WNID_RE.match(t.id) for t in targets)
    lambda_ids = {n.id for n in flow.dag.nodes if isinstance(n, LambdaMDRun)}
    # Every LambdaMDRun named like a trial is selected; the rest are burn-in/free MD.
    assert {i for i in lambda_ids if i.startswith("t")} == {t.id for t in targets}
