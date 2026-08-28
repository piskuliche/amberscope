"""Guard for ``docs/user/tutorials/rem-diagnostics.md``.

Replica-exchange diagnostics behave unlike every other preset: the nodes attach to
the *target* rather than to a ``ScopeStateSlice``, ``states=`` is irrelevant to
them, and their outputs are exchange-indexed and never reach the trial collector.
The page states all three; they are asserted here.  The page footer names this
module.

Mirrors ``tests/injection/test_rem_injection.py``.  Nothing is launched.
"""

from __future__ import annotations

import networkx as nx

from amberstudio.flows import FlowABFEProduction

from amberscope.injection import AnalysisSpec, inject_analysis
from amberscope.injection.selectors import exchange_trials
from amberscope.worknodes import ScopeStateSlice
from amberscope.worknodes.rem import ScopeREMWalkerTrajectory
from amberscope.worknodes.trialcollect import _CSV_TYPES


def _flow(name: str = "abfe") -> FlowABFEProduction:
    """The page's flow, verbatim."""
    return FlowABFEProduction(
        name=name,
        end_trial_complex=4,
        end_trial_binder=2,
        heating_restraint_mask=":1-10",
    )


def _exchange_targets(flow: FlowABFEProduction) -> list:
    """The production trials, asserting they really do run with exchange on.

    ``FlowABFEProduction`` builds its production ``LambdaMDRun`` nodes with
    ``exchange=True``, so the shipped flow is exactly the case this preset targets.
    Asserted rather than assumed: if that default flips, this says so.
    """
    targets = exchange_trials(flow.dag)
    assert targets and all(getattr(t.node, "exchange", False) for t in targets)
    return targets


def test_the_tutorial_snippet_builds_the_quoted_graph() -> None:
    """The counts the page prints: 11 nodes per exchanging target, no slices, and --
    because ``collect=False, report=False`` -- no collector and no reporter."""
    flow = _flow()
    targets = _exchange_targets(flow)
    assert len(targets) == 6

    result = inject_analysis(
        flow,
        AnalysisSpec.rem(),
        select=exchange_trials,
        collect=False,
        report=False,
    )

    assert nx.is_directed_acyclic_graph(flow.dag)
    assert len(AnalysisSpec.rem()) == 11
    assert len(result.analysis_nodes) == 6 * 11 == 66
    assert len(result.slices) == 0
    assert len(result.created_nodes) == 66
    assert result.collector is None
    assert result.reporter is None


def test_rem_nodes_attach_to_the_target_not_to_a_slice() -> None:
    """The page's "target-attached" box.

    Still exactly one predecessor -- that is what keeps the ancestor-collision guard
    from firing -- but for this family it is the ``LambdaMDRun`` itself, because
    ``ScopeStateSlice`` does not forward ``Remlog``.
    """
    flow = _flow()
    target_ids = {t.node.id for t in _exchange_targets(flow)}

    result = inject_analysis(flow, AnalysisSpec.rem(), select=exchange_trials, collect=False, report=False)

    roots = [n for n in result.analysis_nodes if isinstance(n, ScopeREMWalkerTrajectory)]
    assert len(roots) == 6
    for root in roots:
        predecessors = list(flow.dag.predecessors(root))
        assert len(predecessors) == 1, root.id
        assert predecessors[0].id in target_ids
        assert not isinstance(predecessors[0], ScopeStateSlice)


def test_the_window_list_does_not_change_the_rem_node_count() -> None:
    """The page says ``states=`` is irrelevant here: a remlog is per *run*, so
    slicing more windows out of it must not duplicate the diagnostics."""
    counts = []
    for states in (("first",), ("first", "last"), ("first", "last", 0.5)):
        flow = _flow()
        _exchange_targets(flow)
        result = inject_analysis(
            flow,
            AnalysisSpec.rem(),
            select=exchange_trials,
            states=states,
            collect=False,
            report=False,
        )
        counts.append(len(result.analysis_nodes))

    assert counts == [66, 66, 66]


def test_no_environment_gates_a_rem_factory_out() -> None:
    """The page's note: a ladder is worth diagnosing on a binder leg exactly as much
    as on a complex one, so REM factories carry no capability requirements."""
    flow = _flow()
    _exchange_targets(flow)

    result = inject_analysis(flow, AnalysisSpec.rem(), select=exchange_trials, collect=False, report=False)

    assert result.skipped == []
    assert len([n for n in result.analysis_nodes if "_binder_" in n.id]) == 2 * 11


def test_rem_outputs_are_exchange_indexed_and_excluded_from_the_collector() -> None:
    """The page's "by design, not a gap" box.

    ``ScopeTrialCollector`` builds a frame axis from frame-dense MD sources and
    left-merges counts onto it.  Doing that to an exchange-indexed count yields a
    number that means nothing -- not an error, a wrong answer.  So no ``ScopeREM*``
    artifact is in the collector's input types.
    """
    from amberscope.artifacts import analysis as artifacts

    rem_artifacts = [getattr(artifacts, name) for name in artifacts.__all__ if name.startswith("ScopeREM")]
    assert len(rem_artifacts) == 13

    for artifact_class in rem_artifacts:
        assert artifact_class not in _CSV_TYPES, artifact_class.__name__


def test_the_spec_knobs_the_page_documents_are_validated() -> None:
    """``rem_exchange_interval`` and ``rem_blocks``, with their bounds."""
    import pytest

    spec = AnalysisSpec.rem(rem_exchange_interval=2.0, rem_blocks=4)
    assert spec.rem_exchange_interval == 2.0
    assert spec.rem_blocks == 4

    with pytest.raises(ValueError, match="rem_exchange_interval must be > 0"):
        AnalysisSpec.rem(rem_exchange_interval=0.0)
    with pytest.raises(ValueError, match="rem_blocks must be >= 2"):
        AnalysisSpec.rem(rem_blocks=1)
