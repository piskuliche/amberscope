"""Regression test for the ancestor-collision invariant the injector relies on.

``amberstudio.schedulers.schedulers.BaseScheduler.get_output_from_ancestors``
(schedulers.py:161) raises ``RuntimeError`` whenever two ancestors of a node
emit the same artifact type under the same binding, unless the consumer sets
``takes_multiple_artifacts`` / ``takes_multiple_nodes``.  This is the single
most important structural invariant behind ``ScopeStateSlice`` and the
injector's "one analysis chain per (target, window)" rule: two slices wired
into one ordinary analysis node (which does not opt in to multiple ancestors)
must trip this guard.

This test proves the guard actually fires for amberscope's specific shape --
two ``ScopeStateSlice``-shaped ``BaseTrajectoryFile`` outputs feeding one
``LigandRMSD`` node -- and that ``inject_analysis`` itself never produces that
shape (see ``test_inject.py::test_no_two_slices_share_a_successor`` for the
complementary "never happens in practice" check).
"""

from __future__ import annotations

import logging
from pathlib import Path

import networkx as nx
import pytest

from amberstudio.artifacts import ArtifactContainer, BatchArtifacts, PipelineArtifacts
from amberstudio.artifacts.trajectory import ComplexProteinLigandTrajectoryNC
from amberstudio.artifacts.topology import ComplexProteinLigandTopology
from amberstudio.schedulers.schedulers import BaseScheduler
from amberstudio.worknodes.analysis.rmsd import LigandRMSD

from amberscope.worknodes import ScopeStateSlice


def _write(path: Path, text: str = "x") -> Path:
    path.write_text(text, encoding="utf-8")
    return path


def test_two_stateslices_feeding_one_analysis_node_raises(tmp_path: Path) -> None:
    """Two ``ScopeStateSlice`` nodes feeding one plain analysis node collides."""
    slice_a = ScopeStateSlice(wnid="scope_slice_a", state="first")
    slice_b = ScopeStateSlice(wnid="scope_slice_b", state="last")
    child = LigandRMSD("ligand_rmsd_child")

    dag = nx.DiGraph()
    dag.add_edge(slice_a, child)
    dag.add_edge(slice_b, child)

    # LigandRMSD does not opt into multiple ancestors emitting the same type.
    assert child.takes_multiple_artifacts is False
    assert child.takes_multiple_nodes is False

    traj_a = ComplexProteinLigandTrajectoryNC(_write(tmp_path / "complex_sys_0.00000.nc"))
    traj_b = ComplexProteinLigandTrajectoryNC(_write(tmp_path / "complex_sys_1.00000.nc"))

    artifacts = PipelineArtifacts(
        "pipeline",
        {
            slice_a.id: BatchArtifacts("batch_a", {"sys": ArtifactContainer("sys", [traj_a])}),
            slice_b.id: BatchArtifacts("batch_b", {"sys": ArtifactContainer("sys", [traj_b])}),
        },
    )

    with pytest.raises(RuntimeError, match=r"ComplexProteinLigandTrajectoryNC"):
        BaseScheduler.get_output_from_ancestors(dag, child, artifacts, logging.getLogger(__name__))


def test_one_stateslice_feeding_one_analysis_node_does_not_collide(tmp_path: Path) -> None:
    """A single slice (the shape the injector always produces) never collides,
    even when it forwards several distinct artifact types (trajectory + topology)."""
    slice_a = ScopeStateSlice(wnid="scope_slice_a", state="first")
    child = LigandRMSD("ligand_rmsd_child")

    dag = nx.DiGraph()
    dag.add_edge(slice_a, child)

    traj = ComplexProteinLigandTrajectoryNC(_write(tmp_path / "complex_sys_0.00000.nc"))
    topo = ComplexProteinLigandTopology(_write(tmp_path / "complex_sys.parm7"))

    artifacts = PipelineArtifacts(
        "pipeline",
        {slice_a.id: BatchArtifacts("batch_a", {"sys": ArtifactContainer("sys", [traj, topo])})},
    )

    result = BaseScheduler.get_output_from_ancestors(dag, child, artifacts, logging.getLogger(__name__))
    assert result["sys"].get_as_list("ComplexProteinLigandTrajectoryNC") is not None
