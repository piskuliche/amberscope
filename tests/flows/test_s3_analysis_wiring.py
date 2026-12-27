"""Wiring tests for ``s3_analysis_url`` across the flows and the injector.

No boto3 client is ever constructed: a recording ``_FakeMover`` is injected via the
``s3_mover`` parameter (amberscope's house style, see
``flows/trajectoryanalysis.py``), so these run in the default pytest sequence.
"""

from __future__ import annotations

from typing import Any

import networkx as nx
import pytest

from amberstudio.flows import FlowABFEProduction

from amberscope.flows import ScopeMDAnalysisFlow, TrajectoryAnalysisFlow
from amberscope.injection import AnalysisSpec, inject_analysis
from amberscope.worknodes.s3analysis import (
    DEFAULT_ANALYSIS_ARTIFACT_TYPES,
    HAS_S3_SUPPORT,
    ScopeS3AnalysisBackup,
    build_s3_analysis_node,
)

from tests._s3_fakes import filter_keys, keys_from_uploads

pytestmark = pytest.mark.skipif(
    not HAS_S3_SUPPORT,
    reason="amberstudio S3Backup is unavailable (boto3/zstandard not installed)",
)

_S3_URL = "s3://test-bucket/analysis"
ABFE_KWARGS = {"heating_restraint_mask": ":1-10"}


class _FakeMover:
    """Records ``upload`` calls instead of touching S3."""

    def __init__(self) -> None:
        self.calls: list[tuple[Any, str]] = []

    def upload(self, local_path: Any, remote_path: str, logger: Any = None, **kwargs: Any) -> None:
        self.calls.append((local_path, remote_path))

    def list_keys(self, remote_prefix: Any, logger: Any = None) -> list[str]:
        """``S3Mover.list_keys``: what the recorded uploads put under the prefix."""
        del logger
        return filter_keys(keys_from_uploads(self.calls), remote_prefix)


# ---------------------------------------------------------------------------
# ScopeMDAnalysisFlow
# ---------------------------------------------------------------------------


def test_mdanalysis_flow_without_url_creates_no_node() -> None:
    """``s3_analysis_url=None`` is the default and adds nothing to the graph."""
    flow = ScopeMDAnalysisFlow("nos3", spec=AnalysisSpec.rmsd())

    assert flow.s3_analysis_node is None
    assert not any(isinstance(node, ScopeS3AnalysisBackup) for node in flow.dag.nodes)
    for node in flow.analysis_nodes:
        assert list(flow.dag.successors(node)) == [flow.leaf]


def test_mdanalysis_flow_wires_a_single_side_branch_funnel() -> None:
    """One shared funnel, fanned into from every analysis node, never on the leaf path."""
    flow = ScopeMDAnalysisFlow("withs3", spec=AnalysisSpec.rmsd(), s3_analysis_url=_S3_URL)

    funnel = flow.s3_analysis_node
    assert isinstance(funnel, ScopeS3AnalysisBackup)
    assert funnel.id == "s3analysis_withs3"
    assert [node for node in flow.dag.nodes if isinstance(node, ScopeS3AnalysisBackup)] == [funnel]

    assert set(flow.dag.predecessors(funnel)) == set(flow.analysis_nodes) | set(flow.terminal_nodes)
    # Side branch: the funnel is terminal and the leaf never depends on it.
    assert list(flow.dag.successors(funnel)) == []
    assert funnel not in set(flow.dag.predecessors(flow.leaf))
    assert nx.is_directed_acyclic_graph(flow.dag)


def test_mdanalysis_flow_accepts_an_injected_mover() -> None:
    """``s3_mover`` short-circuits real ``S3Mover`` construction."""
    mover = _FakeMover()
    flow = ScopeMDAnalysisFlow("mover", spec=AnalysisSpec.rmsd(), s3_analysis_url=_S3_URL, s3_mover=mover)

    assert flow.s3_analysis_node._s3_mover is mover


# ---------------------------------------------------------------------------
# TrajectoryAnalysisFlow
# ---------------------------------------------------------------------------


def test_trajectory_flow_without_url_creates_no_node() -> None:
    flow = TrajectoryAnalysisFlow("tjnos3", logger=False)

    assert flow.s3_analysis_node is None
    assert not any(isinstance(node, ScopeS3AnalysisBackup) for node in flow.dag.nodes)


def test_trajectory_flow_threads_one_contact_stride_to_every_strided_node() -> None:
    default = TrajectoryAnalysisFlow("tjstride", logger=False)
    strided = TrajectoryAnalysisFlow("tjstride5", contacts_step=5, logger=False)
    for flow, expected in ((default, 1), (strided, 5)):
        steps = {
            type(node).__name__: node.step
            for node in flow.dag.nodes
            if type(node).__name__
            in {"ProteinLigandContacts", "ProteinLigandSaltBridgeAnalysis", "ProteinLigandWaterBridgeAnalysis"}
        }
        assert steps == dict.fromkeys(steps, expected)
        assert len(steps) == 3


@pytest.mark.parametrize("step", [0, -1])
def test_trajectory_flow_refuses_a_stride_below_one(step: int) -> None:
    with pytest.raises(ValueError, match="contacts_step must be >= 1"):
        TrajectoryAnalysisFlow("tjbadstride", contacts_step=step, logger=False)


def test_trajectory_flow_wires_a_single_side_branch_funnel() -> None:
    flow = TrajectoryAnalysisFlow("tjs3", s3_analysis_url=_S3_URL, logger=False)

    funnel = flow.s3_analysis_node
    assert isinstance(funnel, ScopeS3AnalysisBackup)
    assert funnel.id == "s3analysis_tjs3"
    assert [node for node in flow.dag.nodes if isinstance(node, ScopeS3AnalysisBackup)] == [funnel]

    predecessors = set(flow.dag.predecessors(funnel))
    assert len(predecessors) >= 12
    assert list(flow.dag.successors(funnel)) == []
    assert set(flow.dag.predecessors(flow.leaf)) == {
        node for node in flow.dag.nodes if node.id == f"analysis_report_{flow.name}"
    }
    assert nx.is_directed_acyclic_graph(flow.dag)


# ---------------------------------------------------------------------------
# inject_analysis
# ---------------------------------------------------------------------------


def _abfe_flow(name: str) -> FlowABFEProduction:
    return FlowABFEProduction(name=name, end_trial_complex=1, end_trial_binder=1, **ABFE_KWARGS)


def test_inject_without_url_creates_no_node() -> None:
    flow = _abfe_flow("injnos3")
    result = inject_analysis(flow, AnalysisSpec.rmsd(), states=("first",))

    assert result.s3_analysis_node is None
    assert not any(isinstance(node, ScopeS3AnalysisBackup) for node in flow.dag.nodes)


def test_inject_wires_a_single_side_branch_funnel() -> None:
    flow = _abfe_flow("injs3")
    mover = _FakeMover()
    result = inject_analysis(
        flow,
        AnalysisSpec.rmsd(),
        states=("first",),
        s3_analysis_url=_S3_URL,
        s3_mover=mover,
    )

    funnel = result.s3_analysis_node
    assert isinstance(funnel, ScopeS3AnalysisBackup)
    assert funnel.id == "scope_s3_analysis"
    assert funnel._s3_mover is mover
    assert funnel in result.created_nodes
    # `fails_system` defaults to False on every created node, the S3 uploader included:
    # a transient upload failure must never poison the free-energy system it observes.
    assert funnel.fails_system is False

    expected_parents = set(result.analysis_nodes)
    if result.collector is not None:
        expected_parents.add(result.collector)
    if result.reporter is not None:
        expected_parents.add(result.reporter)
    assert set(flow.dag.predecessors(funnel)) == expected_parents

    # Side branch: nothing downstream depends on the upload succeeding.
    assert list(flow.dag.successors(funnel)) == []
    assert funnel not in set(flow.dag.predecessors(flow.leaf))
    assert nx.is_directed_acyclic_graph(flow.dag)


def test_inject_funnel_reaches_the_report_and_the_derived_contact_outputs() -> None:
    """The three artifacts the production failure cost us, back on the upload path.

    `AnalysisHTMLReport` used to die on its input-type contract, so no
    `AnalysisReportHTML` existed for the funnel to collect; and nothing wired
    `ContactFrequencySummary` / `ContactBarcodePlot`, so their outputs were absent
    too. All four types are already in `DEFAULT_ANALYSIS_ARTIFACT_TYPES` -- the gap
    was upstream, in what the funnel's parents produced.
    """
    from amberscope.artifacts.analysis import (
        AnalysisReportHTML,
        ContactBarcodePlotPNG,
        ContactFrequencyBlockSummaryCSVFile,
        ContactFrequencySummaryCSVFile,
    )

    flow = _abfe_flow("injs3contacts")
    result = inject_analysis(
        flow,
        AnalysisSpec.default() | AnalysisSpec.report(),
        states=("first",),
        s3_analysis_url=_S3_URL,
        s3_mover=_FakeMover(),
    )

    funnel = result.s3_analysis_node
    assert funnel is not None

    # `output_artifact_types` lives in the decorator's closure, not on the instance,
    # so pair each artifact with the node class that writes it.
    parent_types = {type(parent).__name__ for parent in flow.dag.predecessors(funnel)}
    for producer, artifact_type in (
        ("AnalysisHTMLReport", AnalysisReportHTML),
        ("ContactFrequencySummary", ContactFrequencySummaryCSVFile),
        ("ContactBarcodePlot", ContactBarcodePlotPNG),
    ):
        assert producer in parent_types, producer
        assert artifact_type in funnel.artifact_types, artifact_type.__name__

    # Only written when `block_average=True`, which the default spec leaves off --
    # the reason `AnalysisHTMLReport` must tolerate partial inputs regardless.
    assert ContactFrequencyBlockSummaryCSVFile in funnel.artifact_types


# ---------------------------------------------------------------------------
# build_s3_analysis_node
# ---------------------------------------------------------------------------


def test_builder_returns_none_without_a_url() -> None:
    assert build_s3_analysis_node(None, wnid="unused", flow_name="flow") is None


def test_builder_uses_the_default_allow_list_and_exclude_suffixes() -> None:
    node = build_s3_analysis_node(_S3_URL, wnid="builder_defaults", flow_name="flow", logger=False)

    assert node.exclude_suffixes == (".nc", ".dcd", ".rst7", ".parm7")
    # Derived, not a magic number: adding an analysis artifact widens the
    # allow-list, and this assertion is about the builder passing it through.
    assert tuple(node.artifact_types) == DEFAULT_ANALYSIS_ARTIFACT_TYPES


# ---------------------------------------------------------------------------
# s3_analysis_kwargs (the seam a re-analysis run publishes through)
# ---------------------------------------------------------------------------


def test_inject_forwards_s3_analysis_kwargs_to_the_builder() -> None:
    """Before this existed, ``inject_analysis`` passed exactly four arguments through,
    so nothing outside could pin the published group name to a source backup's."""
    from amberscope.worknodes.s3analysis import ScopeRerunS3AnalysisBackup

    flow = _abfe_flow("injs3kwargs")
    result = inject_analysis(
        flow,
        AnalysisSpec.rmsd(),
        states=("first",),
        s3_analysis_url=_S3_URL,
        s3_mover=_FakeMover(),
        s3_analysis_kwargs={
            "node_cls": ScopeRerunS3AnalysisBackup,
            "unique_hash": "a1b2c3d4",
            "date_str": "2026-06-30",
        },
    )

    funnel = result.s3_analysis_node
    assert type(funnel) is ScopeRerunS3AnalysisBackup
    assert funnel.unique_hash == "a1b2c3d4"
    assert funnel._current_date_str() == "2026-06-30"
    # Everything else about the wiring is unchanged.
    assert funnel.id == "scope_s3_analysis"
    assert list(flow.dag.successors(funnel)) == []


def test_s3_analysis_kwargs_is_ignored_without_a_url() -> None:
    flow = _abfe_flow("injs3kwargsnourl")
    result = inject_analysis(
        flow,
        AnalysisSpec.rmsd(),
        states=("first",),
        s3_analysis_kwargs={"date_str": "2026-06-30"},
    )
    assert result.s3_analysis_node is None


def test_the_default_wiring_is_untouched_by_the_new_parameter() -> None:
    """``s3_analysis_kwargs=None`` must build exactly what it built before."""
    flow = _abfe_flow("injs3default")
    result = inject_analysis(
        flow,
        AnalysisSpec.rmsd(),
        states=("first",),
        s3_analysis_url=_S3_URL,
        s3_mover=_FakeMover(),
        s3_analysis_kwargs=None,
    )
    assert type(result.s3_analysis_node) is ScopeS3AnalysisBackup
