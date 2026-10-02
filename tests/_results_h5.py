"""Shared check: amberstudio's ``results_h5`` node is invisible to injection.

``results_h5=True`` makes an amberstudio production flow add one ``resultsh5_<name>``
node fed by ``xml_<name>`` and ``mbar_<name>`` and feeding ``leaf_<name>``.  Injection
must neither create different nodes because of it nor rewire it: the same analysis
graph is built with the flag on or off, and the new node keeps exactly its own edges.
"""

from __future__ import annotations

import inspect
from typing import Any, Callable

import networkx as nx
import pytest

from amberscope.injection import AnalysisSpec

#: RMSD + REM spans per-trial analysis *and* the flow-level REM path, which reads the
#: same ``xml``/``mbar`` outputs ``resultsh5`` hangs off.
RESULTS_H5_SPEC = AnalysisSpec.rmsd() | AnalysisSpec.rem()


def require_results_h5(flow_cls: type) -> None:
    """Skip when the installed amberstudio flow predates the ``results_h5`` keyword."""
    if "results_h5" not in inspect.signature(flow_cls).parameters:
        pytest.skip(f"the installed amberstudio {flow_cls.__name__} has no `results_h5` keyword")


def assert_results_h5_is_neutral(
    build: Callable[[bool], Any],
    inject: Callable[..., Any],
    name: str,
    **inject_kwargs: Any,
) -> None:
    """Inject into ``build(False)`` and ``build(True)`` and compare the two graphs.

    Args:
        build: ``results_h5 -> flow``; must give the flow ``name``.
        inject: The injector under test (``inject_analysis`` and friends).
        name: The flow name, used to compose the amberstudio node ids.
        **inject_kwargs: Forwarded to ``inject``.
    """
    off_flow, on_flow = build(False), build(True)
    off = inject(off_flow, RESULTS_H5_SPEC, **inject_kwargs)
    on = inject(on_flow, RESULTS_H5_SPEC, **inject_kwargs)

    assert sorted(n.id for n in on.created_nodes) == sorted(n.id for n in off.created_nodes)
    assert nx.is_directed_acyclic_graph(on_flow.dag)

    off_ids = {n.id for n in off_flow.dag.nodes}
    on_ids = {n.id for n in on_flow.dag.nodes}
    resultsh5_id = f"resultsh5_{name}"
    assert on_ids - off_ids == {resultsh5_id}
    assert off_ids <= on_ids

    resultsh5 = next(n for n in on_flow.dag.nodes if n.id == resultsh5_id)
    assert {p.id for p in on_flow.dag.predecessors(resultsh5)} == {f"xml_{name}", f"mbar_{name}"}
    assert {s.id for s in on_flow.dag.successors(resultsh5)} == {on_flow.leaf.id}

    # Every other edge is unchanged: the flag adds exactly the three resultsh5 edges.
    off_edges = {(a.id, b.id) for a, b in off_flow.dag.edges}
    on_edges = {(a.id, b.id) for a, b in on_flow.dag.edges}
    assert off_edges <= on_edges
    assert {edge for edge in on_edges - off_edges} == {
        (f"xml_{name}", resultsh5_id),
        (f"mbar_{name}", resultsh5_id),
        (resultsh5_id, on_flow.leaf.id),
    }
