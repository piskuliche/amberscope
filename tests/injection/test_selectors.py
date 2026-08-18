"""Selector tests against a real ``FlowABFEProduction`` graph."""

from __future__ import annotations

import networkx as nx
import pytest

from amberstudio.flows import FlowABFEProduction
from amberstudio.worknodes import BaseWorkNode
from amberstudio.worknodes.mdalchemical import BaseLambdaMDWorkNode, LambdaMDRun

from amberscope.injection.selectors import (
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
