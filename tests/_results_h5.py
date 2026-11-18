"""Shared check: amberstudio's ``results_h5`` node is invisible to injection.

``results_h5=True`` makes an amberstudio production flow add a ``resultsh5_<name>``
archive (``BaseFlow.attach_results_h5``) fed by ``xml_<name>`` and ``mbar_<name>``,
plus whatever pose producers the flow wires as ``pose_inputs`` (``filter_inputcomplex``,
``filterboresch``, ``coion_restraint_complex``, ``filter_inputbinder``, ... -- the set
grows with the flows), and feeding ``leaf_<name>``.  With embedding off
(``results_h5="off"``) injection must neither create different nodes because of it nor
rewire it: the same analysis graph is built with the flag on or off, and no
amberscope-created node is wired into an archive.  With embedding on (the default) the
only difference is one ``ScopeResultsH5Payload`` per fed archive, fed by analysis nodes
and edged into that archive -- nothing else of the archive's wiring changes.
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

    The archive's own wiring is amberstudio's business, so it is checked only for what
    injection could break: the primary archive still reads ``xml``/``mbar`` (pose
    inputs may join them), it still feeds ``leaf``, and **no** amberscope node -- id
    starting with the injector's ``wnid_prefix`` -- touches any archive.

    Args:
        build: ``results_h5 -> flow``; must give the flow ``name``.
        inject: The injector under test (``inject_analysis`` and friends).
        name: The flow name, used to compose the amberstudio node ids.
        **inject_kwargs: Forwarded to ``inject``.
    """
    neutral_kwargs = {**inject_kwargs, "results_h5": "off"}
    off_flow, on_flow = build(False), build(True)
    off = inject(off_flow, RESULTS_H5_SPEC, **neutral_kwargs)
    on = inject(on_flow, RESULTS_H5_SPEC, **neutral_kwargs)

    assert sorted(n.id for n in on.created_nodes) == sorted(n.id for n in off.created_nodes)
    assert nx.is_directed_acyclic_graph(on_flow.dag)
    scope_prefix = f"{inject_kwargs.get('wnid_prefix', 'scope')}_"

    def _is_scope(node_id: str) -> bool:
        return node_id.startswith(scope_prefix)

    off_ids = {n.id for n in off_flow.dag.nodes}
    on_ids = {n.id for n in on_flow.dag.nodes}
    resultsh5_id = f"resultsh5_{name}"
    archive_ids = on_ids - off_ids
    assert off_ids <= on_ids
    assert resultsh5_id in archive_ids
    assert all(node_id.startswith("resultsh5_") for node_id in archive_ids), archive_ids

    archives = [n for n in on_flow.dag.nodes if n.id in archive_ids]
    for archive in archives:
        predecessors = {p.id for p in on_flow.dag.predecessors(archive)}
        successors = {s.id for s in on_flow.dag.successors(archive)}
        assert not {i for i in predecessors | successors if _is_scope(i)}, (archive.id, predecessors, successors)
        if archive.id == resultsh5_id:
            assert predecessors >= {f"xml_{name}", f"mbar_{name}"}, predecessors
            assert successors == {on_flow.leaf.id}

    # Every other edge is unchanged: the flag only adds edges into and out of archives.
    off_edges = {(a.id, b.id) for a, b in off_flow.dag.edges}
    on_edges = {(a.id, b.id) for a, b in on_flow.dag.edges}
    assert off_edges <= on_edges
    added = on_edges - off_edges
    assert all(a in archive_ids or b in archive_ids for a, b in added), added
    assert not {edge for edge in added if _is_scope(edge[0]) or _is_scope(edge[1])}, added

    _assert_embedding_adds_only_payloads(build, inject, name, on_flow, **inject_kwargs)


def _assert_embedding_adds_only_payloads(
    build: Callable[[bool], Any],
    inject: Callable[..., Any],
    name: str,
    neutral_flow: Any,
    **inject_kwargs: Any,
) -> None:
    """With the default ``results_h5``, the graph differs from the neutral one by payloads alone.

    One payload feeds the primary archive; its parents are injected nodes; its only child is
    the archive; and every edge it adds is one of those.  Without an archive there is none.
    """
    embed_kwargs = {k: v for k, v in inject_kwargs.items() if k != "results_h5"}
    off_flow, on_flow = build(False), build(True)
    assert not inject(off_flow, RESULTS_H5_SPEC, **embed_kwargs).payloads
    on = inject(on_flow, RESULTS_H5_SPEC, **embed_kwargs)

    (payload,) = on.payloads
    scope_prefix = f"{inject_kwargs.get('wnid_prefix', 'scope')}_"
    created = {n.id for n in on.created_nodes}
    assert payload.id == f"{scope_prefix}results_h5_resultsh5_{name}"
    assert payload.fails_system is False
    assert [s.id for s in on_flow.dag.successors(payload)] == [f"resultsh5_{name}"]
    parents = {p.id for p in on_flow.dag.predecessors(payload)}
    assert parents and parents <= created, parents - created

    neutral_edges = {(a.id, b.id) for a, b in neutral_flow.dag.edges}
    embedded_edges = {(a.id, b.id) for a, b in on_flow.dag.edges}
    assert neutral_edges <= embedded_edges
    assert all(payload.id in edge for edge in embedded_edges - neutral_edges)
    assert nx.is_directed_acyclic_graph(on_flow.dag)
