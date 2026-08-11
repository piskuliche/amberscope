"""``ScopeRerunFlow`` wiring: the closure selector, the sources, and the guards.

Key-set equivalence with a live run is asserted separately, in
``tests/flows/test_rerun_key_equivalence.py``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import networkx as nx
import pytest

from amberscope.flows import ScopeRerunFlow as ExportedScopeRerunFlow
from amberscope.flows.rerun import ScopeRerunFlow, build_rerun_sources, rerun_selector
from amberscope.injection import AnalysisSpec, LigandTarget
from amberscope.injection.inject import dual_topology_ligands
from amberscope.injection.selectors import production_trials
from amberscope.rerun.keys import md_node_id
from amberscope.worknodes.rerunsource import ScopeRerunSource
from amberscope.worknodes.stateslice import ScopeStateSlice

SPEC = AnalysisSpec.rmsd()


def _source(tmp_path: Path, trial: int, leg: str, *, env: str | None = None, **kwargs: Any) -> ScopeRerunSource:
    return ScopeRerunSource(
        md_node_id(trial, leg, "abfe"),
        trial_dir=tmp_path / "__trials__" / f"t{trial}_{leg}",
        trial=trial,
        leg=leg,
        env=env or leg,
        **kwargs,
    )


def test_the_flow_is_exported_for_printflow() -> None:
    """``printflow --module amberscope.flows ScopeRerunFlow`` resolves by attribute."""
    assert ExportedScopeRerunFlow is ScopeRerunFlow
    from amberscope import flows

    assert "ScopeRerunFlow" in flows.__all__


def test_every_source_hangs_off_root(tmp_path: Path) -> None:
    sources = [_source(tmp_path, 0, "complex"), _source(tmp_path, 1, "complex")]
    flow = ScopeRerunFlow(sources=sources, spec=SPEC, states=("first",))
    for source in sources:
        assert flow.dag.has_edge(flow.root, source)


def test_each_source_gets_one_slice_per_window(tmp_path: Path) -> None:
    sources = [_source(tmp_path, 0, "complex")]
    flow = ScopeRerunFlow(sources=sources, spec=SPEC, states=("first", "last"))
    slices = [node for node in flow.dag.nodes if isinstance(node, ScopeStateSlice)]
    assert len(slices) == 2
    for sliced in slices:
        assert list(flow.dag.predecessors(sliced)) == sources


def test_the_selector_bypasses_the_lambda_md_run_isinstance_test(tmp_path: Path) -> None:
    """``production_trials`` funnels through ``select_lambda_nodes``, whose
    ``isinstance(node, LambdaMDRun)`` test a ``ScopeRerunSource`` cannot pass -- and
    must not pretend to. The closure selector is the supported way around it."""
    sources = [_source(tmp_path, 0, "complex")]
    flow = ScopeRerunFlow(sources=sources, spec=SPEC, states=("first",))
    assert production_trials(flow.dag) == []
    assert [target.node for target in rerun_selector(sources)(flow.dag)] == sources


def test_the_selector_reports_the_alchemical_kind_and_the_instance_env(tmp_path: Path) -> None:
    """``kind='lambda'`` is what makes the injector build slices; ``env`` off the
    instance is what makes environment gating apply to CBFE's ``binder_src`` legs,
    whose node ids ``TRIAL_WNID_RE`` cannot parse."""
    source = _source(tmp_path, 0, "binder_src", env="binder", stage="vdw")
    (target,) = rerun_selector([source])(nx.DiGraph())
    assert target.kind == "lambda"
    assert target.env == "binder"
    assert target.trial == 0
    assert target.stage == "vdw"
    assert target.reverse is False


def test_one_collector_and_one_reporter_span_every_trial(tmp_path: Path) -> None:
    sources = [_source(tmp_path, t, leg) for leg in ("complex", "binder") for t in (0, 1)]
    flow = ScopeRerunFlow(sources=sources, spec=SPEC, states=("first",))
    collectors = [node for node in flow.dag.nodes if type(node).__name__ == "ScopeTrialCollector"]
    reporters = [node for node in flow.dag.nodes if type(node).__name__ == "ScopeTrialReport"]
    assert len(collectors) == 1
    assert len(reporters) == 1
    assert flow.collector is collectors[0]
    assert flow.reporter is reporters[0]


def test_environment_gating_drops_protein_analyses_on_the_binder_leg(tmp_path: Path) -> None:
    flow = ScopeRerunFlow(sources=[_source(tmp_path, 0, "binder")], spec=SPEC, states=("first",))
    assert not any("protein_rmsd" in node.id for node in flow.analysis_nodes)
    assert flow.injection.skipped


def test_the_graph_stays_acyclic(tmp_path: Path) -> None:
    flow = ScopeRerunFlow(sources=[_source(tmp_path, 0, "complex")], spec=SPEC, states=("first", "last"))
    assert nx.is_directed_acyclic_graph(flow.dag)


def test_an_empty_source_list_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="at least one ScopeRerunSource"):
        ScopeRerunFlow(sources=[], spec=SPEC)


def test_duplicate_source_ids_are_refused(tmp_path: Path) -> None:
    """Two nodes sharing an id collide in the DAG *and* in the published S3 keys."""
    source = _source(tmp_path, 0, "complex")
    duplicate = _source(tmp_path, 0, "complex")
    with pytest.raises(ValueError, match="Duplicate ScopeRerunSource ids"):
        ScopeRerunFlow(sources=[source, duplicate], spec=SPEC)


def test_uploading_node_ids_covers_analysis_collector_and_reporter(tmp_path: Path) -> None:
    flow = ScopeRerunFlow(sources=[_source(tmp_path, 0, "complex")], spec=SPEC, states=("first",))
    node_ids = flow.uploading_node_ids()
    assert node_ids == sorted(set(node_ids)), "sorted and de-duplicated"
    assert "scope_trial_collect" in node_ids
    assert "scope_trial_report" in node_ids
    assert all(node.id in node_ids for node in flow.analysis_nodes)
    # Slices never upload -- they only carry the trajectory to the analysis nodes.
    assert not any(node.id in node_ids for node in flow.slices)


def test_build_rerun_sources_reads_exchange_off_the_payload(tmp_path: Path) -> None:
    """A remlog only exists when the original ``LambdaMDRun`` ran with ``exchange=True``,
    and ``exchange_trials`` reads the flag at DAG-build time."""
    from amberscope.rerun.index import FLOW_NAME_FROM_SCRIPT, FlowName
    from amberscope.rerun.keys import RunGroup
    from amberscope.rerun.stage import KIND_REMLOG, KIND_TOPOLOGY, KIND_TRAJECTORY, StagedRun, StagedTrial, TrialPayload

    group = RunGroup("jmc28", "a1b2c3d4", "2026-06-30")

    def _trial(trial: int, *, with_remlog: bool) -> StagedTrial:
        directory = tmp_path / f"t{trial}_complex"
        payload = TrialPayload(trial=trial, leg="complex", env="complex", directory=directory)
        payload.files[KIND_TOPOLOGY] = [directory / "complex_jmc28.parm7"]
        payload.files[KIND_TRAJECTORY] = [directory / "complex_jmc28_0.00000.nc"]
        if with_remlog:
            payload.files[KIND_REMLOG] = [directory / "remd_jmc28.log"]
        return StagedTrial(
            trial=trial,
            leg="complex",
            env="complex",
            directory=directory,
            node_id=md_node_id(trial, "complex", "abfe"),
            payload=payload,
        )

    staged = StagedRun(
        cwd=tmp_path,
        sysname="jmc28",
        group=group,
        flow_name=FlowName("abfe", FLOW_NAME_FROM_SCRIPT),
        system_dir=tmp_path / "jmc28",
        seed_dir=tmp_path / "jmc28" / "__seed__",
        artifact_map_path=tmp_path / "jmc28" / "artifactmap.yaml",
        trials=[_trial(1, with_remlog=False), _trial(0, with_remlog=True)],
    )

    sources = build_rerun_sources(staged)
    assert [source.id for source in sources] == ["t0_complex_abfe", "t1_complex_abfe"], "sorted by (trial, leg)"
    assert sources[0].exchange is True
    assert sources[1].exchange is False


# ---------------------------------------------------------------------------
# Per-ligand scoping (ATTMOS/amberscope#28)
# ---------------------------------------------------------------------------


def test_no_ligands_reproduces_the_existing_rerun_graph(tmp_path: Path) -> None:
    """The safety argument for adding ``ligands`` to the rerun path, in one test.

    ``tests/injection/test_inject.py::test_no_ligands_reproduces_the_existing_graph``
    pins the same property at the injector; this restates it one layer up, because
    it is the rerun layer's node ids that become published S3 key components.
    """
    spec = AnalysisSpec.default() | AnalysisSpec.report()
    sources = [_source(tmp_path, 0, "complex"), _source(tmp_path, 1, "binder", env="binder")]

    without = ScopeRerunFlow(sources=sources, spec=spec, states=("first", "last"))
    with_empty = ScopeRerunFlow(sources=sources, spec=spec, states=("first", "last"), ligands=())

    assert [node.id for node in without.injection.created_nodes] == [
        node.id for node in with_empty.injection.created_nodes
    ]
    assert without.injection.provenance == with_empty.injection.provenance
    assert len(without.dag.nodes) == len(with_empty.dag.nodes)


def test_ligands_reach_the_injector_and_label_the_node_ids(tmp_path: Path) -> None:
    """A label changes *every* per-ligand node id, which is what makes the rerun's
    published keys equal a live dual-topology run's rather than an unlabeled one's."""
    sources = [_source(tmp_path, 0, "complex")]
    flow = ScopeRerunFlow(
        sources=sources,
        spec=AnalysisSpec.ligand_rmsd(),
        states=("last",),
        ligands=dual_topology_ligands(),
    )
    assert sorted(node.id for node in flow.analysis_nodes) == [
        "scope_ligand_rmsd_t0_complex_abfe_last_lig1",
        "scope_ligand_rmsd_t0_complex_abfe_last_lig2",
    ]
    assert flow.ligands == dual_topology_ligands()


def test_two_ligands_on_a_cbfe_binder_src_leg_are_refused(tmp_path: Path) -> None:
    """Guard A lives at the flow because only here does the leg survive: the injector
    collapses ``binder_src``/``binder_dst`` into one ``binder`` environment."""
    sources = [_source(tmp_path, 0, "binder_src", env="binder")]
    with pytest.raises(ValueError, match="binder_src"):
        ScopeRerunFlow(sources=sources, spec=SPEC, states=("last",), ligands=dual_topology_ligands())


def test_one_ligand_on_a_cbfe_binder_src_leg_is_allowed(tmp_path: Path) -> None:
    sources = [_source(tmp_path, 0, "binder_src", env="binder")]
    flow = ScopeRerunFlow(
        sources=sources,
        spec=AnalysisSpec.ligand_rmsd(),
        states=("last",),
        ligands=(LigandTarget(label="lig1", selection="resname L01"),),
    )
    assert [node.id for node in flow.analysis_nodes] == ["scope_ligand_rmsd_t0_binder_src_abfe_last_lig1"]
