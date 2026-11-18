"""``inject_analysis(results_h5=...)``: one payload per fed archive, wired payload -> archive.

DAG-only. The payload node itself is covered in ``tests/worknodes/test_resultsh5payload.py``; the
"nothing else changes" guarantee per flow family is ``tests/_results_h5.py``.
"""

from __future__ import annotations

from pathlib import Path

import networkx as nx
import pytest

from amberstudio import Pipeline
from amberstudio.flows import FlowABFEProduction, FlowASFEProduction
from amberstudio.schedulers import ReferenceScheduler
from amberstudio.worknodes import ResultsH5Archive

from tests.injection.test_inject import _write_system

from amberscope.injection import AnalysisSpec, inject_analysis
from amberscope.worknodes import ScopeResultsH5Payload

ABFE_KWARGS = {"heating_restraint_mask": ":1-10"}


def _abfe(name: str = "abfe", **kwargs) -> FlowABFEProduction:
    return FlowABFEProduction(
        name=name, end_trial_complex=2, end_trial_binder=1, results_h5=True, **{**ABFE_KWARGS, **kwargs}
    )


def test_the_default_embeds_every_analysis_node_and_the_collector() -> None:
    flow = _abfe()
    result = inject_analysis(flow, AnalysisSpec.rmsd() | AnalysisSpec.rem())
    (payload,) = result.payloads
    assert isinstance(payload, ScopeResultsH5Payload)
    assert payload.tier == "trajectory"
    assert payload.id == "scope_results_h5_resultsh5_abfe"
    assert {p.id for p in flow.dag.predecessors(payload)} == {n.id for n in result.analysis_nodes} | {
        result.collector.id
    }
    assert list(flow.dag.successors(payload)) == [flow.node_by_id("resultsh5_abfe")]
    assert payload in result.created_nodes
    assert payload.fails_system is False
    assert payload.attrs["states"] == ["first", "last"]
    assert "_ligand_rmsd" in payload.attrs["spec_factories"] or any(
        "ligand_rmsd" in name for name in payload.attrs["spec_factories"]
    )
    assert nx.is_directed_acyclic_graph(flow.dag)


def test_summary_tier_and_prefix_reach_the_payload() -> None:
    flow = _abfe()
    (payload,) = inject_analysis(flow, AnalysisSpec.rmsd(), results_h5="summary", wnid_prefix="sc").payloads
    assert payload.tier == "summary"
    assert payload.id == "sc_results_h5_resultsh5_abfe"


def test_off_adds_nothing() -> None:
    flow = _abfe()
    result = inject_analysis(flow, AnalysisSpec.rmsd(), results_h5="off")
    assert result.payloads == []
    assert not any(isinstance(n, ScopeResultsH5Payload) for n in flow.dag.nodes)


def test_an_unknown_tier_is_refused_before_anything_is_built() -> None:
    flow = _abfe()
    n_nodes = flow.dag.number_of_nodes()
    with pytest.raises(ValueError, match="results_h5"):
        inject_analysis(flow, AnalysisSpec.rmsd(), results_h5="everything")
    assert flow.dag.number_of_nodes() == n_nodes


def test_a_flow_without_an_archive_gets_no_payload() -> None:
    flow = FlowABFEProduction(name="abfe", end_trial_complex=2, end_trial_binder=1, **ABFE_KWARGS)
    assert inject_analysis(flow, AnalysisSpec.rmsd()).payloads == []


def test_asfe_both_feeds_only_the_primary_archive() -> None:
    flow = FlowASFEProduction("asfe", heating_restraint_mask=":1", vacuum_leg="both", results_h5=True)
    result = inject_analysis(flow, AnalysisSpec.rmsd())
    (payload,) = result.payloads
    assert [s.id for s in flow.dag.successors(payload)] == ["resultsh5_asfe"]
    reweight = flow.node_by_id("resultsh5_reweight_asfe")
    assert not any(isinstance(p, ScopeResultsH5Payload) for p in flow.dag.predecessors(reweight))


def test_a_pipeline_of_two_flows_gets_one_payload_each_without_cross_talk(tmp_path: Path) -> None:
    _write_system(tmp_path, "1")
    pipeline = Pipeline(
        "two_flows",
        cwd=tmp_path,
        scheduler=ReferenceScheduler(max_cores=1, max_gpus=1, allow_gpu_oversubscription=True),
        ignore_checkpoint=True,
    )
    pipeline.append_flow(_abfe("one"))
    pipeline.append_flow(_abfe("two"))
    result = inject_analysis(pipeline, AnalysisSpec.rmsd(), states=("last",))

    dag = pipeline.flow
    by_archive = {next(iter(dag.successors(p))).id: p for p in result.payloads}
    assert set(by_archive) == {"resultsh5_one", "resultsh5_two"}
    for name, payload in (("one", by_archive["resultsh5_one"]), ("two", by_archive["resultsh5_two"])):
        archive = pipeline.node_map[f"resultsh5_{name}"]
        assert isinstance(archive, ResultsH5Archive)
        parents = list(dag.predecessors(payload))
        assert parents
        # Every parent observes a trial of this flow: its id carries this flow's suffix.
        assert all(p.id.endswith(f"_{name}") or f"_{name}_" in p.id for p in parents), [p.id for p in parents]
        # The collector pools both flows, so it joins neither payload.
        assert result.collector not in parents
    assert nx.is_directed_acyclic_graph(dag)
    assert all(p.id in pipeline.node_map for p in result.payloads)
