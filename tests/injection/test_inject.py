"""Injector tests: wiring shape, invariants, and pickle round-tripping."""

from __future__ import annotations

import pickle
from dataclasses import replace
from pathlib import Path

import networkx as nx
import pytest

from amberstudio import Pipeline
from amberstudio.flows import BaseFlow, FlowABFEProduction, FlowRBFEOptProduction
from amberstudio.schedulers import ReferenceScheduler
from amberstudio.worknodes.md import MDRun

from tests._workspace_harness import require_plotly, require_prolif

from amberscope.injection import (
    AnalysisSpec,
    InjectionResult,
    LigandTarget,
    inject_analysis,
    inject_dual_topology_analysis,
)
from amberscope.injection.selectors import production_trials, select_md_nodes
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

    # Under the default `enforce_env=True`, the complex leg (4 targets) keeps all 4
    # `rmsd()` factories, but the ligand-only binder leg (2 targets) keeps only
    # `_ligand_rmsd`: 4 * 2 * 4 + 2 * 2 * 1 = 36.
    n_complex_targets, n_binder_targets = 4, 2
    n_windows = 2
    n_complex_factories, n_binder_factories = len(spec.factories), 1
    expected_analysis = (
        n_complex_targets * n_windows * n_complex_factories + n_binder_targets * n_windows * n_binder_factories
    )
    assert expected_analysis == 36
    assert len(result.analysis_nodes) == expected_analysis
    assert isinstance(result.collector, ScopeTrialCollector)
    assert isinstance(result.reporter, ScopeTrialReport)
    # 12 slices + 36 analysis + collector + reporter
    assert len(result.created_nodes) == 12 + expected_analysis + 2


def test_inject_node_and_edge_counts_match_the_wiring_rules() -> None:
    flow = _abfe_flow()
    nodes_before = flow.dag.number_of_nodes()
    edges_before = flow.dag.number_of_edges()

    spec = AnalysisSpec.rmsd()
    result = inject_analysis(flow, spec, states=("first", "last"))

    n_slices = 12
    # 4 complex targets x 2 windows x 4 factories + 2 binder targets x 2 windows x 1
    # factory (`_ligand_rmsd` only, under the default `enforce_env=True`).
    n_analysis = 4 * 2 * len(spec.factories) + 2 * 2 * 1
    assert n_analysis == 36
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


# ------------------------------------------------------------ derived factories


def _by_type(nodes, type_name: str) -> list:
    return [node for node in nodes if type(node).__name__ == type_name]


def test_derived_contact_nodes_hang_off_their_parent_not_the_slice() -> None:
    """The second level exists, and it is wired after `ProteinLigandContacts`.

    `ContactFrequencySummary` and `ContactBarcodePlot` read `ProLIFContactsCSVFile`,
    not the trajectory, so wiring them off the slice would starve them.
    """
    flow = _abfe_flow()
    result = inject_analysis(flow, AnalysisSpec.default(), states=("first", "last"))

    contacts = _by_type(result.analysis_nodes, "ProteinLigandContacts")
    summaries = _by_type(result.analysis_nodes, "ContactFrequencySummary")
    barcodes = _by_type(result.analysis_nodes, "ContactBarcodePlot")

    # 4 complex targets x 2 windows; the binder leg gates out.
    assert len(contacts) == len(summaries) == len(barcodes) == 4 * 2

    contact_ids = {node.id for node in contacts}
    for node in (*summaries, *barcodes):
        predecessors = list(flow.dag.predecessors(node))
        assert len(predecessors) == 1, f"{node.id} has {len(predecessors)} parents"
        assert predecessors[0].id in contact_ids


def test_derived_contact_nodes_feed_the_report_and_s3_but_not_the_collector() -> None:
    """Why this bug mattered: the report and the uploader read their parents.

    `AnalysisHTMLReport` renders placeholders for whatever it does not receive, and
    `ScopeS3AnalysisBackup` uploads what its parents produced -- so a missing second
    level silently costs three report cards and three S3 objects. `ScopeTrialCollector`
    is the deliberate exception: it excludes frame-reduced tables (`_CSV_TYPES`).
    """
    from amberscope.worknodes.s3analysis import HAS_S3_SUPPORT

    if not HAS_S3_SUPPORT:
        pytest.skip("amberstudio S3Backup is unavailable (boto3/zstandard not installed)")

    flow = _abfe_flow()
    result = inject_analysis(
        flow,
        AnalysisSpec.default() | AnalysisSpec.report(),
        states=("last",),
        s3_analysis_url="s3://test-bucket/analysis",
    )

    derived = _by_type(result.analysis_nodes, "ContactFrequencySummary") + _by_type(
        result.analysis_nodes, "ContactBarcodePlot"
    )
    assert derived

    reports = _by_type(result.analysis_nodes, "AnalysisHTMLReport")
    assert reports
    report_parent_ids = {p.id for report in reports for p in flow.dag.predecessors(report)}
    assert {node.id for node in derived} <= report_parent_ids

    assert result.s3_analysis_node is not None
    s3_parent_ids = {p.id for p in flow.dag.predecessors(result.s3_analysis_node)}
    assert {node.id for node in derived} <= s3_parent_ids

    assert result.collector is not None
    collector_parent_ids = {p.id for p in flow.dag.predecessors(result.collector)}
    assert not (collector_parent_ids & {node.id for node in derived})
    assert set(result.collector.provenance).isdisjoint({node.id for node in derived})


def test_derived_factories_are_gated_out_with_their_parent() -> None:
    flow = _abfe_flow()
    result = inject_analysis(flow, AnalysisSpec.contacts(), states=("last",))

    binder_nodes = [n for n in result.analysis_nodes if result.provenance[n.id]["env"] == "binder"]
    assert binder_nodes == []

    # 4 complex targets x 1 window x (1 factory + 2 derived).
    assert len(result.analysis_nodes) == 4 * 3


def test_a_derived_factory_without_its_parent_is_rejected_at_spec_construction() -> None:
    """Fail where the mistake is, not silently at injection time."""
    from amberscope.injection.spec import AnalysisSpec as Spec
    from amberscope.injection.spec import _contact_barcode, _ligand_rmsd

    with pytest.raises(ValueError, match="absent from `factories`"):
        Spec(factories=(_ligand_rmsd,), derived_factories=(_contact_barcode,))

    def _unmarked(spec, wnid, target): ...

    with pytest.raises(ValueError, match="not marked"):
        Spec(factories=(_ligand_rmsd,), derived_factories=(_unmarked,))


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


# --------------------------------------------------------------- environment gating


def test_enforce_env_true_drops_protein_factories_on_the_binder_leg() -> None:
    flow = _abfe_flow()
    result = inject_analysis(flow, AnalysisSpec.default(), states=("last",), enforce_env=True)

    binder_nodes = [n for n in result.analysis_nodes if result.provenance[n.id]["env"] == "binder"]
    complex_nodes = [n for n in result.analysis_nodes if result.provenance[n.id]["env"] == "complex"]

    # 2 binder targets x 1 window x 1 kept factory (`_ligand_rmsd`). Both derived
    # contact factories require protein, so they gate out with their parent.
    assert len(binder_nodes) == 2
    # 4 complex targets x 1 window x (6 factories + 2 derived), all of `.default()`.
    assert len(complex_nodes) == 4 * (6 + 2)


def test_enforce_env_false_builds_every_factory_regardless_of_environment() -> None:
    flow = _abfe_flow()
    result = inject_analysis(flow, AnalysisSpec.default(), states=("last",), enforce_env=False)

    binder_nodes = [n for n in result.analysis_nodes if result.provenance[n.id]["env"] == "binder"]
    complex_nodes = [n for n in result.analysis_nodes if result.provenance[n.id]["env"] == "complex"]

    assert len(binder_nodes) == 2 * (6 + 2)
    assert len(complex_nodes) == 4 * (6 + 2)
    assert result.skipped == []


def test_injection_result_skipped_names_the_gated_factories_and_missing_capabilities() -> None:
    flow = _abfe_flow()
    result = inject_analysis(flow, AnalysisSpec.default(), states=("last",))

    binder_ids = {t.id for t in result.targets if t.env == "binder"}
    assert binder_ids

    skipped_by_target: dict[str, set[str]] = {}
    for target_id, factory_name, missing in result.skipped:
        assert "protein" in missing
        skipped_by_target.setdefault(target_id, set()).add(factory_name)

    # Every binder target gates out the same 7 protein-requiring `.default()`
    # factories -- 5 direct, plus both derived contact factories, which carry the
    # same `requires` as their parent so they never outlive it.
    assert set(skipped_by_target) == binder_ids
    for names in skipped_by_target.values():
        assert names == {
            "ligand_pose_rmsd",
            "protein_rmsd",
            "binding_site_rmsd",
            "contacts",
            "hbonds",
            "contact_frequency",
            "contact_barcode",
        }


def test_enforce_env_false_records_no_skips() -> None:
    flow = _abfe_flow()
    result = inject_analysis(flow, AnalysisSpec.default(), states=("last",), enforce_env=False)
    assert result.skipped == []


def test_a_target_gated_to_nothing_gets_no_slice_at_all() -> None:
    """A `binding_site_rmsd`-only spec needs both protein and ligand: the binder leg
    (ligand-only) gates to zero factories and must get no `ScopeStateSlice` either --
    an orphan slice would become a graph leaf copying a trajectory for no consumer."""
    flow = _abfe_flow()
    result = inject_analysis(flow, AnalysisSpec.binding_site_rmsd(), states=("last",))

    binder_targets = [t for t in result.targets if t.env == "binder"]
    assert binder_targets

    slice_ids_by_target_prefix = {s.id for s in result.slices}
    for target in binder_targets:
        assert not any(sid.startswith(f"scope_slice_{target.id}") for sid in slice_ids_by_target_prefix)
    # The complex leg is unaffected: it still gets one slice per target/window.
    assert len(result.slices) == 4  # 4 complex targets x 1 window
    assert len(result.analysis_nodes) == 4
    skipped_target_ids = {target_id for target_id, _factory_name, _missing in result.skipped}
    assert skipped_target_ids == {t.id for t in binder_targets}


def test_fully_gated_target_produces_no_orphan_leaf_in_the_dag() -> None:
    flow = _abfe_flow()
    nodes_before = flow.dag.number_of_nodes()
    inject_analysis(flow, AnalysisSpec.binding_site_rmsd(), states=("last",), collect=False, report=False)

    # Only the 4 complex-leg slice+analysis pairs were added; nothing for the binder leg.
    assert flow.dag.number_of_nodes() == nodes_before + 4 + 4
    assert nx.is_directed_acyclic_graph(flow.dag)


def test_regression_default_spec_creates_zero_protein_nodes_on_binder_targets() -> None:
    """Named regression test for the RP-2119 production failure.

    `inject_analysis(abfe_flow, AnalysisSpec.default(), select=production_trials, ...)`
    used to build protein-requiring analysis nodes on the ligand-in-water binder leg,
    which then failed with `ValueError: Protein selection matched 0 atoms: protein`.
    """
    flow = _abfe_flow()
    result = inject_analysis(flow, AnalysisSpec.default(), states=("first", "last"))

    protein_requiring = {
        "ligand_pose_rmsd",
        "protein_rmsd",
        "binding_site_rmsd",
        "contacts",
        "hbonds",
        "contact_frequency",
        "contact_barcode",
    }
    for node in result.analysis_nodes:
        entry = result.provenance[node.id]
        if entry["env"] == "binder":
            factory_name = node.id.split("scope_", 1)[-1].rsplit("_t", 1)[0]
            assert factory_name not in protein_requiring, (
                f"binder-leg node {node.id!r} was built from a protein-requiring factory"
            )

    # Positive control: the same run still builds protein nodes on the complex leg.
    complex_envs = [result.provenance[n.id]["env"] for n in result.analysis_nodes]
    assert "complex" in complex_envs
    n_complex_nodes = sum(1 for env in complex_envs if env == "complex")
    n_binder_nodes = sum(1 for env in complex_envs if env == "binder")
    assert n_complex_nodes == 4 * 2 * (6 + 2)
    assert n_binder_nodes == 2 * 2 * 1


# --------------------------------------------------------------------- fails_system


def test_created_nodes_default_to_fails_system_false() -> None:
    flow = _abfe_flow()
    result = inject_analysis(flow, AnalysisSpec.rmsd(), states=("last",))

    assert result.created_nodes
    for node in result.created_nodes:
        assert node.fails_system is False, f"{node.id} has fails_system={node.fails_system!r}"


def test_fails_system_true_is_applied_to_every_created_node() -> None:
    flow = _abfe_flow()
    result = inject_analysis(flow, AnalysisSpec.rmsd(), states=("last",), fails_system=True)

    assert result.created_nodes
    for node in result.created_nodes:
        assert node.fails_system is True, f"{node.id} has fails_system={node.fails_system!r}"


def test_fails_system_false_covers_the_s3_uploader() -> None:
    from amberscope.worknodes.s3analysis import HAS_S3_SUPPORT

    if not HAS_S3_SUPPORT:
        pytest.skip("amberstudio S3Backup is unavailable (boto3/zstandard not installed)")

    flow = _abfe_flow()
    result = inject_analysis(
        flow,
        AnalysisSpec.rmsd(),
        states=("last",),
        s3_analysis_url="s3://test-bucket/analysis",
    )

    assert result.s3_analysis_node is not None
    assert result.s3_analysis_node.fails_system is False
    assert result.s3_analysis_node in result.created_nodes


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

    # 12 slices + 36 analysis (gated, see test_inject_creates_one_slice_per_target_and_window)
    # + collector + reporter.
    expected = 12 + 36 + 2
    assert len(result.created_nodes) == expected
    assert abfe_pipeline.flow.number_of_nodes() == nodes_before + expected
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


def test_injected_pipeline_with_derived_factories_round_trips_through_pickle(
    abfe_pipeline: Pipeline,
) -> None:
    """`derives_from` must not cost the graph its picklability.

    The marker is set on the factory object rather than wrapping it precisely so
    module-level factories keep pickling by reference -- a wrapper would break
    checkpoint restore for any pipeline carrying a two-level analysis subgraph.
    """
    result = inject_analysis(abfe_pipeline, AnalysisSpec.default(), states=("first", "last"))

    derived_ids = {
        node.id
        for node in result.analysis_nodes
        if type(node).__name__ in ("ContactFrequencySummary", "ContactBarcodePlot")
    }
    assert derived_ids

    restored = pickle.loads(pickle.dumps(abfe_pipeline))
    restored_by_id = {node.id: node for node in restored.flow.nodes}
    assert derived_ids <= set(restored_by_id)
    assert restored.flow.number_of_edges() == abfe_pipeline.flow.number_of_edges()

    # The second-level edge survives the round trip, not just the node.
    for node_id in derived_ids:
        predecessors = list(restored.flow.predecessors(restored_by_id[node_id]))
        assert len(predecessors) == 1
        assert type(predecessors[0]).__name__ == "ProteinLigandContacts"


def test_injected_pipeline_with_gating_and_fails_system_round_trips(abfe_pipeline: Pipeline) -> None:
    """`fails_system` is an instance attribute absent from `protected_attrs`, so it
    must survive a checkpoint-style pickle round trip along with the gated graph shape."""
    result = inject_analysis(
        abfe_pipeline,
        AnalysisSpec.default(),
        states=("last",),
        fails_system=True,
    )
    assert result.created_nodes
    assert result.skipped  # binder leg gated some factories out

    restored = pickle.loads(pickle.dumps(abfe_pipeline))
    restored_by_id = {node.id: node for node in restored.flow.nodes}
    for node in result.created_nodes:
        assert restored_by_id[node.id].fails_system is True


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


# --------------------------------------------------------------- per-ligand injection


LIGANDS = (
    LigandTarget(label="lig1", selection="resid 1"),
    LigandTarget(label="lig2", selection="resid 2"),
)


def _rbfeopt_flow(name: str = "rbfeopt") -> FlowRBFEOptProduction:
    return FlowRBFEOptProduction(name=name, end_trial_complex=1, end_trial_binder=1, **ABFE_KWARGS)


def test_no_ligands_reproduces_the_existing_graph() -> None:
    """The whole change must be invisible to every caller who passes no ligands.

    Node-for-node and wnid-for-wnid, not merely "the same count": the per-ligand
    loop runs once with ``spec.ligand`` unset, and the suffix it builds must be the
    ligand-free one. Anything else silently renames every existing analysis node.
    """
    spec = AnalysisSpec.default() | AnalysisSpec.report()

    baseline = _abfe_flow("abfe_baseline")
    explicit = _abfe_flow("abfe_baseline")

    without = inject_analysis(baseline, spec, states=("first", "last"))
    with_empty = inject_analysis(explicit, spec, states=("first", "last"), ligands=())

    assert [node.id for node in without.created_nodes] == [node.id for node in with_empty.created_nodes]
    assert without.provenance == with_empty.provenance
    assert len(baseline.dag.nodes) == len(explicit.dag.nodes)


def test_two_ligands_build_one_chain_each() -> None:
    flow = _rbfeopt_flow()
    result = inject_analysis(flow, AnalysisSpec.ligand_rmsd(), states=("last",), ligands=LIGANDS)

    rmsd_ids = sorted(node.id for node in result.analysis_nodes)
    assert rmsd_ids == [
        "scope_ligand_rmsd_t1_binder_rbfeopt_last_lig1",
        "scope_ligand_rmsd_t1_binder_rbfeopt_last_lig2",
        "scope_ligand_rmsd_t1_complex_rbfeopt_last_lig1",
        "scope_ligand_rmsd_t1_complex_rbfeopt_last_lig2",
    ]
    assert nx.is_directed_acyclic_graph(flow.dag)


def test_two_ligands_share_one_state_slice() -> None:
    """The slice is per (target, window). Duplicating it per ligand would copy the
    trajectory twice for two analyses of the same frames -- the concrete cost that
    makes one injection better than two."""
    flow = _rbfeopt_flow()
    result = inject_analysis(flow, AnalysisSpec.ligand_rmsd(), states=("first", "last"), ligands=LIGANDS)

    slice_ids = sorted(node.id for node in result.slices)
    assert slice_ids == [
        "scope_slice_t1_binder_rbfeopt_first",
        "scope_slice_t1_binder_rbfeopt_last",
        "scope_slice_t1_complex_rbfeopt_first",
        "scope_slice_t1_complex_rbfeopt_last",
    ]
    # Both ligands' nodes hang off the same slice.
    for slice_node in result.slices:
        successors = list(flow.dag.successors(slice_node))
        assert len(successors) == 2, "one node per ligand, off one slice"


def test_two_ligands_share_one_collector_and_one_reporter() -> None:
    """Two ``inject_analysis`` calls would give two of each; the second reporter's
    ``scope-trial-report.html`` would then clobber the first at ``leaf``."""
    flow = _rbfeopt_flow()
    result = inject_analysis(flow, AnalysisSpec.default() | AnalysisSpec.report(), ligands=LIGANDS)

    assert result.collector is not None
    assert result.reporter is not None
    assert len([n for n in flow.dag.nodes if isinstance(n, ScopeTrialCollector)]) == 1
    assert len([n for n in flow.dag.nodes if isinstance(n, ScopeTrialReport)]) == 1

    # Both ligands' direct nodes, and the shared one, reach that single collector --
    # so the two ligands are comparable in one table. Derived nodes stay out, as they
    # always have: they are already reduced over frames and carry no frame axis.
    collected = set(result.collector.provenance)
    assert {
        "scope_ligand_rmsd_t1_complex_rbfeopt_last_lig1",
        "scope_ligand_rmsd_t1_complex_rbfeopt_last_lig2",
        "scope_protein_rmsd_t1_complex_rbfeopt_last",
    } <= collected
    assert not any("contact_frequency" in node_id or "contact_barcode" in node_id for node_id in collected)


def test_ligand_free_factories_are_built_once() -> None:
    """``_protein_rmsd`` describes the system, not a ligand.

    Building it per ligand would double the compute *and* emit two nodes carrying the
    same unlabeled ``protein-rmsd`` metric under the same provenance -- recreating the
    stats pooling the label exists to prevent, one factory over.
    """
    flow = _rbfeopt_flow()
    result = inject_analysis(
        flow, AnalysisSpec.ligand_rmsd() | AnalysisSpec.protein_rmsd(), states=("last",), ligands=LIGANDS
    )

    protein = [node for node in result.analysis_nodes if "protein_rmsd" in node.id]
    complex_protein = [node for node in protein if "complex" in node.id]
    assert len(complex_protein) == 1, "one shared protein RMSD per (target, window)"
    assert not complex_protein[0].id.endswith(("_lig1", "_lig2"))


def test_derived_nodes_hang_off_their_own_ligands_parent() -> None:
    """The subtle one: ``node_by_factory`` is per ligand.

    ``ContactFrequencySummary`` derives from ``ProteinLigandContacts``. Sharing one
    ``node_by_factory`` across the ligand loop would bind both summaries to whichever
    contacts node was built last, so one ligand's summary would silently describe the
    other ligand's contacts.
    """
    require_prolif()
    flow = _rbfeopt_flow()
    result = inject_analysis(flow, AnalysisSpec.contacts(), states=("last",), ligands=LIGANDS)

    summaries = {
        node.id: node for node in result.analysis_nodes if node.id.startswith("scope_contact_frequency_t1_complex")
    }
    assert set(summaries) == {
        "scope_contact_frequency_t1_complex_rbfeopt_last_lig1",
        "scope_contact_frequency_t1_complex_rbfeopt_last_lig2",
    }
    for label in ("lig1", "lig2"):
        summary = summaries[f"scope_contact_frequency_t1_complex_rbfeopt_last_{label}"]
        parents = [parent.id for parent in flow.dag.predecessors(summary)]
        assert parents == [f"scope_contacts_t1_complex_rbfeopt_last_{label}"]


def test_each_report_sees_one_artifact_per_class() -> None:
    """One report per (target, window, ligand), because the scheduler demands it.

    ``AnalysisHTMLReport`` sets neither ``takes_multiple_artifacts`` nor
    ``takes_multiple_nodes``, so ``BaseScheduler.get_output_from_ancestors`` raises
    ``RuntimeError`` when two ancestors deliver the same artifact class -- before
    ``_run`` is ever entered. This asserts the scheduler's own condition directly:
    no two predecessors of a report may declare the same output type.
    """
    require_plotly()
    flow = _rbfeopt_flow()
    result = inject_analysis(flow, AnalysisSpec.default() | AnalysisSpec.report(), states=("last",), ligands=LIGANDS)

    reports = [node for node in result.analysis_nodes if node.id.startswith("scope_report_")]
    # One window x two ligands, on the complex leg only: `_report` requires "protein",
    # so the binder leg is gated out entirely before any ligand loop runs.
    assert len(reports) == 2
    assert all("complex" in node.id for node in reports)

    for report_node in reports:
        seen: dict[str, str] = {}
        for parent in flow.dag.predecessors(report_node):
            for artifact_type in getattr(parent, "output_artifact_types", ()) or ():
                name = artifact_type.__name__
                assert name not in seen, (
                    f"{report_node.id} has two ancestors emitting {name}: {seen[name]} and {parent.id}. "
                    "The scheduler rejects this before _run."
                )
                seen[name] = parent.id


def test_duplicate_ligand_labels_are_rejected() -> None:
    flow = _rbfeopt_flow()
    with pytest.raises(ValueError, match="labels must be unique"):
        inject_analysis(
            flow,
            AnalysisSpec.ligand_rmsd(),
            ligands=(LigandTarget(label="lig1", selection="resid 1"), LigandTarget(label="lig1", selection="resid 2")),
        )


def test_inject_dual_topology_analysis_wires_both_ligands() -> None:
    require_plotly()
    flow = _rbfeopt_flow()

    result = inject_dual_topology_analysis(
        flow, ligand1="resid 1", ligand2="resid 2", labels=("lig1", "lig2"), states=("last",)
    )

    assert nx.is_directed_acyclic_graph(flow.dag)
    assert result.collector is not None and result.reporter is not None
    rmsd = sorted(node.id for node in result.analysis_nodes if node.id.startswith("scope_ligand_rmsd_"))
    assert rmsd == [
        "scope_ligand_rmsd_t1_binder_rbfeopt_last_lig1",
        "scope_ligand_rmsd_t1_binder_rbfeopt_last_lig2",
        "scope_ligand_rmsd_t1_complex_rbfeopt_last_lig1",
        "scope_ligand_rmsd_t1_complex_rbfeopt_last_lig2",
    ]


def test_inject_dual_topology_analysis_defaults_to_the_amberstudio_resnames() -> None:
    """Decision 1 (ATTMOS/amberscope#28): the defaults moved from positional
    ``resid 1``/``resid 2`` to ``resname L01``/``resname L02`` -- the resnames
    ``BaseEdgeBuilder._ROLE_RESNAME_MAP`` actually writes into an edge's topology.

    Node ids only carry the *label* (``lig1``/``lig2``), which stays positional by
    design, so the id list alone cannot distinguish the old default from the new
    one. The actual MDAnalysis selection lands on the created ``LigandRMSD``
    node's ``.selection`` attribute -- that is what must be pinned, in both
    directions: the old ``resid`` default must not silently still be in effect.
    """
    require_plotly()
    flow = _rbfeopt_flow()

    result = inject_dual_topology_analysis(flow, states=("last",))

    assert nx.is_directed_acyclic_graph(flow.dag)
    rmsd_nodes = [node for node in result.analysis_nodes if node.id.startswith("scope_ligand_rmsd_")]
    assert rmsd_nodes
    selections = {node.id: node.selection for node in rmsd_nodes}
    heavy = ("(resname L01) and not name H*", "(resname L02) and not name H*")
    assert all(sel in heavy for sel in selections.values()), selections
    assert not any("resid" in sel for sel in selections.values()), selections


def test_inject_dual_topology_analysis_defaults_match_dual_topology_ligands() -> None:
    """``dual_topology_ligands()`` is the single source of truth (design decision
    1): a caller of either the live injector or ``scopererun --dual-topology`` must
    get the identical pair, or a rerun's node ids -- and selections -- stop
    matching a live run's."""
    from amberscope.injection.inject import dual_topology_ligands

    require_plotly()
    flow = _rbfeopt_flow()
    ligand1, ligand2 = dual_topology_ligands()

    result = inject_dual_topology_analysis(flow, states=("last",))

    rmsd_nodes = [node for node in result.analysis_nodes if node.id.startswith("scope_ligand_rmsd_")]
    lig1_selections = {node.selection for node in rmsd_nodes if node.id.endswith("_lig1")}
    lig2_selections = {node.selection for node in rmsd_nodes if node.id.endswith("_lig2")}
    assert lig1_selections == {f"({ligand1.selection}) and not name H*"}
    assert lig2_selections == {f"({ligand2.selection}) and not name H*"}


def test_per_ligand_nodes_carry_their_ligands_selection_and_label() -> None:
    """The label and the selection must travel together to the node."""
    flow = _rbfeopt_flow()
    result = inject_analysis(flow, AnalysisSpec.ligand_rmsd(), states=("last",), ligands=LIGANDS)

    by_id = {node.id: node for node in result.analysis_nodes}
    lig1 = by_id["scope_ligand_rmsd_t1_complex_rbfeopt_last_lig1"]
    lig2 = by_id["scope_ligand_rmsd_t1_complex_rbfeopt_last_lig2"]
    assert (lig1.selection, lig1.analysis_label) == ("(resid 1) and not name H*", "lig1")
    assert (lig2.selection, lig2.analysis_label) == ("(resid 2) and not name H*", "lig2")


# ---------------------------------------------------------------------------
# Per-target ligands
# ---------------------------------------------------------------------------


_LIG1 = LigandTarget(label="lig1", selection="resname L01")
_LIG2 = LigandTarget(label="lig2", selection="resname L02")


def _scoped_selector(by_node_id: dict[str, tuple[LigandTarget, ...]]):
    """A selector that stamps a different ligand list on each target."""

    def _select(dag: nx.DiGraph):
        return [replace(t, ligands=by_node_id.get(t.id, ())) for t in production_trials(dag)]

    return _select


def test_no_per_target_ligands_reproduces_todays_graph_exactly() -> None:
    """The load-bearing regression pin for the whole per-target mechanism.

    Every caller that predates per-leg scoping leaves ``TargetNode.ligands`` empty and
    must fall through to the call-wide list. If this ever drifts, ABFE/RBFE node ids
    move -- and with them every published S3 key and the live/rerun key equivalence
    that ``tests/flows/test_rerun_key_equivalence.py`` pins.
    """
    spec = AnalysisSpec.rmsd()
    # The SAME flow name for both: it is a component of every production trial id and
    # therefore of every analysis id built from one, so differing names would make the
    # comparison trivially false and this pin worthless.
    flat = inject_analysis(_abfe_flow("abfe"), spec, ligands=(_LIG1, _LIG2))
    stamped = inject_analysis(
        _abfe_flow("abfe"),
        spec,
        select=_scoped_selector({}),  # every target keeps ligands=()
        ligands=(_LIG1, _LIG2),
    )
    assert {n.id for n in stamped.analysis_nodes} == {n.id for n in flat.analysis_nodes}
    assert stamped.analysis_nodes


def test_each_target_gets_only_its_own_ligands() -> None:
    """Two targets, two different lists, in ONE call -- what three calls cannot do
    without colliding on ``scope_trial_collect``."""
    flow = _abfe_flow("split")
    only_lig1 = {t.id: (_LIG1,) for t in production_trials(flow.dag) if t.env == "binder"}
    result = inject_analysis(
        flow,
        AnalysisSpec.ligand_rmsd(),
        select=_scoped_selector({**{t.id: (_LIG1, _LIG2) for t in production_trials(flow.dag)}, **only_lig1}),
    )
    binder = [n.id for n in result.analysis_nodes if "_binder_" in n.id]
    complexed = [n.id for n in result.analysis_nodes if "_complex_" in n.id]

    assert binder and complexed
    assert all(n.endswith("_lig1") for n in binder), binder
    assert any(n.endswith("_lig1") for n in complexed)
    assert any(n.endswith("_lig2") for n in complexed)


def test_a_single_collector_still_spans_every_target_when_ligands_differ() -> None:
    """The reason per-target ligands exist at all: one call, one collector."""
    flow = _abfe_flow("one_collector")
    result = inject_analysis(
        flow,
        AnalysisSpec.ligand_rmsd(),
        select=_scoped_selector({t.id: (_LIG1,) for t in production_trials(flow.dag) if t.env == "binder"}),
        ligands=(_LIG1, _LIG2),
    )
    collectors = [n for n in flow.dag.nodes if isinstance(n, ScopeTrialCollector)]
    assert len(collectors) == 1
    assert result.collector is collectors[0]
    assert len({n.id for n in flow.dag.nodes}) == len(list(flow.dag.nodes)), "duplicate work node id"


def test_duplicate_labels_in_a_targets_own_ligands_are_rejected() -> None:
    """Same rule as the call-wide list, applied where the list actually comes from --
    the labels name the output files."""
    flow = _abfe_flow("dupe")
    first = production_trials(flow.dag)[0]
    with pytest.raises(ValueError, match="labels must be unique"):
        inject_analysis(
            flow,
            AnalysisSpec.ligand_rmsd(),
            select=_scoped_selector({first.id: (_LIG1, LigandTarget(label="lig1", selection="resname L09"))}),
        )


# ------------------------------------------------------------------ results_h5


def test_abfe_results_h5_does_not_change_the_injected_graph() -> None:
    """amberstudio's ``results_h5`` node is fed by ``xml``/``mbar`` and feeds ``leaf``;
    injection must build the same nodes with it on and leave its edges alone."""
    from tests._results_h5 import assert_results_h5_is_neutral, require_results_h5

    require_results_h5(FlowABFEProduction)
    assert_results_h5_is_neutral(
        lambda results_h5: FlowABFEProduction(
            name="abfe", end_trial_complex=4, end_trial_binder=2, results_h5=results_h5, **ABFE_KWARGS
        ),
        inject_analysis,
        "abfe",
    )


def test_dual_topology_results_h5_does_not_change_the_injected_graph() -> None:
    """Same check for the dual-topology RBFE injector."""
    import amberstudio.flows

    from tests._results_h5 import assert_results_h5_is_neutral, require_results_h5

    flow_cls = getattr(amberstudio.flows, "FlowRBFEProduction", None)
    if flow_cls is None:
        pytest.skip("the installed amberstudio has no FlowRBFEProduction")
    require_results_h5(flow_cls)
    assert_results_h5_is_neutral(
        lambda results_h5: flow_cls(
            name="rbfe", end_trial_complex=1, end_trial_binder=1, results_h5=results_h5, **ABFE_KWARGS
        ),
        inject_dual_topology_analysis,
        "rbfe",
    )


# ------------------------------------------------------------------ ASFE vacuum leg


def test_asfe_vacuum_trials_get_ligand_only_analyses() -> None:
    """The gas-phase ``vacuum`` leg holds the ligand alone: nothing protein- or
    water-dependent is built on it, and its replay nodes get nothing at all."""
    from amberstudio.flows import FlowASFEProduction

    flow = FlowASFEProduction(
        name="asfe",
        vacuum_leg="both",
        start_trial_binder=1,
        end_trial_binder=1,
        start_trial_vacuum=1,
        end_trial_vacuum=1,
        **ABFE_KWARGS,
    )
    result = inject_analysis(flow, AnalysisSpec.default(), states=("last",))
    vacuum_ids = sorted(n.id for n in result.created_nodes if "_vacuum_" in n.id)
    assert vacuum_ids == ["scope_ligand_rmsd_t1_vacuum_asfe_last", "scope_slice_t1_vacuum_asfe_last"]
    assert not [n.id for n in result.created_nodes if "reweight" in n.id]
