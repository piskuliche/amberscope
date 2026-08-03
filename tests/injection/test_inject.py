"""Injector tests: wiring shape, invariants, and pickle round-tripping."""

from __future__ import annotations

import pickle
from pathlib import Path

import networkx as nx
import pytest

from amberstudio import Pipeline
from amberstudio.flows import BaseFlow, FlowABFEProduction
from amberstudio.schedulers import ReferenceScheduler
from amberstudio.worknodes.md import MDRun

from amberscope.injection import AnalysisSpec, InjectionResult, inject_analysis
from amberscope.injection.selectors import select_md_nodes
from amberscope.worknodes import ScopeStateSlice, ScopeTrialCollector, ScopeTrialReport

ABFE_KWARGS = {"heating_restraint_mask": ":1-10"}


def _abfe_flow(name: str = "abfe") -> FlowABFEProduction:
    return FlowABFEProduction(name=name, end_trial_complex=4, end_trial_binder=2, **ABFE_KWARGS)


def _write_system(system_root: Path, sysname: str) -> None:
    sysdir = system_root / sysname
    sysdir.mkdir()
    pdb_line = "ATOM      1  C   UNK A   1       0.000   0.000   0.000  1.00  0.00           C\nEND\n"
    for prefix in ("target", "binder", "complex"):
        (sysdir / f"{prefix}_{sysname}.pdb").write_text(pdb_line, encoding="utf-8")
    (sysdir / "binder.lib").write_text("!entry", encoding="utf-8")
    (sysdir / "artifactmap.yaml").write_text(
        "version: 1\n"
        "artifacts:\n"
        "  - id: target_main\n"
        "    class: TargetProteinPDB\n"
        f"    file: target_{sysname}.pdb\n"
        "    kwargs: {}\n"
        "  - id: binder_main\n"
        "    class: BinderLigandPDB\n"
        f"    file: binder_{sysname}.pdb\n"
        "    kwargs: {}\n"
        "  - id: complex_main\n"
        "    class: ComplexProteinLigandPDB\n"
        f"    file: complex_{sysname}.pdb\n"
        "    kwargs: {}\n",
        encoding="utf-8",
    )


# --------------------------------------------------------------------- BaseFlow


def test_inject_creates_one_slice_per_target_and_window() -> None:
    flow = _abfe_flow()
    spec = AnalysisSpec.rmsd()
    result = inject_analysis(flow, spec, states=("first", "last"))

    assert isinstance(result, InjectionResult)
    assert len(result.targets) == 6
    assert len(result.slices) == 6 * 2
    assert len(result.analysis_nodes) == 6 * 2 * len(spec.factories)
    assert isinstance(result.collector, ScopeTrialCollector)
    assert isinstance(result.reporter, ScopeTrialReport)
    # 12 slices + 36 analysis + collector + reporter
    assert len(result.created_nodes) == 50


def test_inject_node_and_edge_counts_match_the_wiring_rules() -> None:
    flow = _abfe_flow()
    nodes_before = flow.dag.number_of_nodes()
    edges_before = flow.dag.number_of_edges()

    spec = AnalysisSpec.rmsd()
    result = inject_analysis(flow, spec, states=("first", "last"))

    n_slices = 12
    n_analysis = 12 * len(spec.factories)
    assert flow.dag.number_of_nodes() == nodes_before + n_slices + n_analysis + 2

    expected_new_edges = (
        n_slices  # lambda_node -> slice
        + n_analysis  # slice -> analysis node
        + n_analysis  # analysis node -> collector
        + 1  # collector -> reporter
        + 1  # reporter -> leaf
    )
    assert flow.dag.number_of_edges() == edges_before + expected_new_edges
    assert result.reporter in flow.dag.predecessors(flow.leaf)


def test_every_injected_analysis_node_has_exactly_one_predecessor() -> None:
    flow = _abfe_flow()
    result = inject_analysis(flow, AnalysisSpec.rmsd(), states=("first", "last"))

    for node in result.analysis_nodes:
        predecessors = list(flow.dag.predecessors(node))
        assert len(predecessors) == 1, f"{node.id} has {[p.id for p in predecessors]}"
        assert isinstance(predecessors[0], ScopeStateSlice)


def test_no_two_slices_share_a_successor() -> None:
    flow = _abfe_flow()
    result = inject_analysis(flow, AnalysisSpec.rmsd(), states=("first", "last"))

    parents_by_successor: dict[str, list[str]] = {}
    for state_slice in result.slices:
        for successor in flow.dag.successors(state_slice):
            parents_by_successor.setdefault(successor.id, []).append(state_slice.id)
    assert parents_by_successor
    assert all(len(parents) == 1 for parents in parents_by_successor.values()), parents_by_successor


def test_injection_leaves_the_dag_acyclic() -> None:
    flow = _abfe_flow()
    inject_analysis(flow, AnalysisSpec.rmsd(), states=("first", "last"))
    assert nx.is_directed_acyclic_graph(flow.dag)


def test_slice_state_matches_the_requested_window() -> None:
    flow = _abfe_flow()
    result = inject_analysis(flow, AnalysisSpec.rmsd(), states=("first", "last", 0.5))
    states = {state_slice.state for state_slice in result.slices}
    assert states == {"first", "last", 0.5}
    assert any(state_slice.id.endswith("_l0p50000") for state_slice in result.slices)


def test_provenance_covers_every_created_analysis_node() -> None:
    flow = _abfe_flow()
    result = inject_analysis(flow, AnalysisSpec.rmsd(), states=("first", "last"))

    for node in [*result.slices, *result.analysis_nodes]:
        entry = result.provenance[node.id]
        assert entry["env"] in ("complex", "binder")
        assert isinstance(entry["trial"], int)
        assert entry["lambda"] in ("first", "last")
        assert entry["source"].startswith("t")

    # The collector received the same mapping, keyed by its predecessors.
    assert result.collector is not None
    assert set(result.collector.provenance) == {n.id for n in result.analysis_nodes}


def test_collector_and_report_can_be_disabled() -> None:
    flow = _abfe_flow()
    result = inject_analysis(flow, AnalysisSpec.rmsd(), collect=False, report=False, states=("last",))
    assert result.collector is None
    assert result.reporter is None
    # Terminal analysis nodes are attached to the flow leaf instead.
    assert all(flow.leaf in flow.dag.successors(node) for node in result.analysis_nodes)


def test_report_requires_collect() -> None:
    flow = _abfe_flow()
    result = inject_analysis(flow, AnalysisSpec.rmsd(), collect=True, report=False, states=("last",))
    assert result.collector is not None
    assert result.reporter is None
    assert flow.leaf in flow.dag.successors(result.collector)


def test_md_targets_need_no_slice() -> None:
    flow = _abfe_flow()
    result = inject_analysis(flow, AnalysisSpec.rmsd(), select=select_md_nodes)

    assert result.slices == []
    assert result.targets
    for node in result.analysis_nodes:
        predecessors = list(flow.dag.predecessors(node))
        assert len(predecessors) == 1
        assert isinstance(predecessors[0], MDRun)


def test_custom_wnid_prefix_is_applied() -> None:
    flow = _abfe_flow()
    result = inject_analysis(flow, AnalysisSpec.rmsd(), wnid_prefix="probe", states=("last",))
    assert all(node.id.startswith("probe_") for node in result.created_nodes)


def test_empty_wnid_prefix_is_rejected() -> None:
    with pytest.raises(ValueError, match="wnid_prefix"):
        inject_analysis(_abfe_flow(), AnalysisSpec.rmsd(), wnid_prefix="")


def test_empty_states_is_rejected_for_lambda_targets() -> None:
    with pytest.raises(ValueError, match="states"):
        inject_analysis(_abfe_flow(), AnalysisSpec.rmsd(), states=())


def test_unsupported_target_type_is_rejected() -> None:
    with pytest.raises(TypeError, match="BaseFlow or a Pipeline"):
        inject_analysis(object(), AnalysisSpec.rmsd())  # type: ignore[arg-type]


def test_injecting_into_a_plain_baseflow_with_no_targets_is_a_no_op() -> None:
    flow = BaseFlow("empty")
    result = inject_analysis(flow, AnalysisSpec.rmsd())
    assert result.created_nodes == []
    assert result.targets == []


# ---------------------------------------------------------------------- Pipeline


@pytest.fixture
def abfe_pipeline(tmp_path: Path) -> Pipeline:
    _write_system(tmp_path, "1")
    pipeline = Pipeline(
        "inject_pipeline",
        cwd=tmp_path,
        scheduler=ReferenceScheduler(max_cores=1, max_gpus=1, allow_gpu_oversubscription=True),
        ignore_checkpoint=True,
    )
    pipeline.append_flow(_abfe_flow())
    return pipeline


def test_inject_into_a_pipeline_adds_the_nodes(abfe_pipeline: Pipeline) -> None:
    nodes_before = abfe_pipeline.flow.number_of_nodes()
    result = inject_analysis(abfe_pipeline, AnalysisSpec.rmsd(), states=("first", "last"))

    assert len(result.created_nodes) == 50
    assert abfe_pipeline.flow.number_of_nodes() == nodes_before + 50
    for node in result.created_nodes:
        assert node.id in abfe_pipeline.node_map
    assert nx.is_directed_acyclic_graph(abfe_pipeline.flow)


def test_pipeline_analysis_nodes_keep_a_single_predecessor(abfe_pipeline: Pipeline) -> None:
    result = inject_analysis(abfe_pipeline, AnalysisSpec.rmsd(), states=("first",))
    for node in result.analysis_nodes:
        predecessors = list(abfe_pipeline.flow.predecessors(node))
        assert len(predecessors) == 1
        assert isinstance(predecessors[0], ScopeStateSlice)


def test_injected_pipeline_round_trips_through_pickle(abfe_pipeline: Pipeline) -> None:
    result = inject_analysis(abfe_pipeline, AnalysisSpec.rmsd(), states=("first", "last"))

    restored = pickle.loads(pickle.dumps(abfe_pipeline))
    restored_ids = {node.id for node in restored.flow.nodes}
    assert {node.id for node in result.created_nodes} <= restored_ids
    assert restored.flow.number_of_edges() == abfe_pipeline.flow.number_of_edges()

    assert result.collector is not None
    restored_collector = next(node for node in restored.flow.nodes if node.id == result.collector.id)
    assert restored_collector.provenance == result.collector.provenance


def test_pipeline_leaves_contain_only_true_leaves_after_injection(abfe_pipeline: Pipeline) -> None:
    """`Pipeline.leaves` must stay authoritative after injection.

    Regression test. `append_node(..., update_leaves="add")` appends the new node but never
    drops the parent that just gained a child, and the terminal fan-in path goes through
    `Pipeline.add_edge`, which does not touch `leaves` at all. Both left stale non-leaves
    behind, which misdirects any later `append_node` using the default `old_worknodes=()`
    and makes `distributed.py` download work directories for non-terminal nodes.
    """
    inject_analysis(abfe_pipeline, AnalysisSpec.rmsd(), states=("first", "last"))

    stale = [n for n in abfe_pipeline.leaves if abfe_pipeline.flow.out_degree(n) != 0]
    assert stale == [], f"stale non-leaves left in Pipeline.leaves: {[n.id for n in stale]}"

    expected = {n.id for n in abfe_pipeline.flow.nodes if abfe_pipeline.flow.out_degree(n) == 0}
    assert {n.id for n in abfe_pipeline.leaves} == expected
    assert len(abfe_pipeline.leaves) == len(set(id(n) for n in abfe_pipeline.leaves))
