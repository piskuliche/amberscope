"""Numerical test of ``ScopeLigandPoseRMSD`` on a real in-memory MDAnalysis universe.

The node fits each frame on the protein backbone and measures the ligand heavy atoms
without fitting them, so a rigid translation or rotation of the ligand in the pocket
must register -- unlike amberstudio's ``LigandRMSD``, which fits the ligand on itself.
"""

from __future__ import annotations

from pathlib import Path

import MDAnalysis as mda
import numpy as np
import pytest
from MDAnalysis.analysis import rms
from MDAnalysis.coordinates.memory import MemoryReader

from amberstudio.artifacts import ArtifactContainer, ComplexProteinLigandTopology, ComplexProteinLigandTrajectoryNC
from amberstudio.worknodes.analysis import rmsd as amberstudio_rmsd

from amberscope.artifacts.analysis import ScopeLigandPoseRMSDDataFile
from amberscope.worknodes.analysis import ScopeLigandPoseRMSD

#: Captured before the test patches ``mda.Universe`` (the same module object).
_REAL_UNIVERSE = mda.Universe

#: Two alanine residues' backbone (N, CA, C, O), not collinear, held fixed.
_PROTEIN_XYZ = np.array(
    [
        [0.0, 0.0, 0.0],
        [1.5, 0.0, 0.0],
        [2.0, 1.4, 0.0],
        [1.3, 2.4, 0.3],
        [3.3, 1.5, -0.4],
        [4.0, 2.8, -0.6],
        [5.5, 2.6, -0.2],
        [6.1, 1.6, 0.5],
    ]
)
#: A three-heavy-atom ligand plus one hydrogen that the selection must exclude.
_LIGAND_HEAVY_XYZ = np.array([[2.0, 5.0, 1.0], [3.4, 5.2, 1.1], [2.6, 6.3, 1.8]])
_LIGAND_H_XYZ = np.array([[1.2, 4.6, 0.7]])


def _rotate_about_centroid(xyz: np.ndarray, degrees: float) -> np.ndarray:
    theta = np.deg2rad(degrees)
    rot = np.array([[np.cos(theta), -np.sin(theta), 0.0], [np.sin(theta), np.cos(theta), 0.0], [0.0, 0.0, 1.0]])
    centroid = xyz.mean(axis=0)
    return (xyz - centroid) @ rot.T + centroid


def _build_universe(box_length: float | None = None) -> _REAL_UNIVERSE:
    """Fixed protein; ligand translated by 2.0 A in frame 1 and rotated in frame 2.

    With ``box_length`` the frames carry a cubic box and frame 1 instead stores the ligand
    one whole box length away: the same pose, written in another periodic image.
    """
    n_protein = len(_PROTEIN_XYZ)
    n_atoms = n_protein + len(_LIGAND_HEAVY_XYZ) + len(_LIGAND_H_XYZ)
    universe = _REAL_UNIVERSE.empty(
        n_atoms,
        n_residues=3,
        atom_resindex=[0] * 4 + [1] * 4 + [2] * 4,
        trajectory=False,
    )
    universe.add_TopologyAttr("names", ["N", "CA", "C", "O"] * 2 + ["C1", "C2", "O1", "H1"])
    universe.add_TopologyAttr("resnames", ["ALA", "ALA", "LIG"])
    universe.add_TopologyAttr("resids", [1, 2, 3])
    # rms.RMSD reads masses even for unweighted fits.
    universe.add_TopologyAttr("masses", [14.007, 12.011, 12.011, 15.999] * 2 + [12.011, 12.011, 15.999, 1.008])

    frame0 = np.vstack([_PROTEIN_XYZ, _LIGAND_HEAVY_XYZ, _LIGAND_H_XYZ])
    frame1 = frame0.copy()
    frame1[n_protein:] += np.array([2.0 if box_length is None else box_length, 0.0, 0.0])
    frame2 = frame0.copy()
    frame2[n_protein:] = _rotate_about_centroid(frame0[n_protein:], 90.0)
    dimensions = None if box_length is None else np.array([[box_length] * 3 + [90.0] * 3] * 3, dtype=np.float32)
    universe.load_new(np.stack([frame0, frame1, frame2]).astype(np.float32), format=MemoryReader, dimensions=dimensions)
    return universe


def test_pose_rmsd_registers_rigid_ligand_motion_in_the_pocket(tmp_path: Path, monkeypatch) -> None:
    top_path = tmp_path / "complex_demo.parm7"
    traj_path = tmp_path / "complex_demo.nc"
    top_path.write_text("parm\n", encoding="utf-8")
    traj_path.write_text("traj\n", encoding="utf-8")

    # BaseMaskedRMSD builds two universes (trajectory and reference): give each its own copy.
    monkeypatch.setattr(amberstudio_rmsd.mda, "Universe", lambda *_args, **_kwargs: _build_universe())

    node = ScopeLigandPoseRMSD(
        "ligand_pose_rmsd",
        ligand_selection="(resname LIG) and not name H*",
        fit_selection="protein and backbone",
        logger=False,
    )
    node.work_dir = tmp_path / "work"
    node.work_dir.mkdir()
    node.input_artifacts = ArtifactContainer(
        "sys", [ComplexProteinLigandTopology(top_path), ComplexProteinLigandTrajectoryNC(traj_path)]
    )

    result = node._run(cwd=tmp_path, sysname="sys")

    out = Path(result["ScopeLigandPoseRMSDDataFile"])
    assert out.name.startswith(ScopeLigandPoseRMSDDataFile.prefix)
    values = np.loadtxt(out)[:, -1]
    assert values.shape == (3,)
    assert values[0] == pytest.approx(0.0, abs=1e-5)
    assert values[1] == pytest.approx(2.0, abs=1e-4)
    assert values[2] > 0.5

    # The rotation is about the ligand's own centroid, so a ligand-on-ligand fit sees
    # no change at all: this is exactly the motion the pose RMSD exists to catch.
    universe = _build_universe()
    ligand = universe.select_atoms("(resname LIG) and not name H*")
    reference = ligand.positions.copy()
    universe.trajectory[2]
    self_fitted = rms.rmsd(ligand.positions, reference, center=True, superposition=True)
    assert self_fitted == pytest.approx(0.0, abs=1e-4)


def test_pose_rmsd_warns_when_the_ligand_is_stored_in_another_periodic_image(tmp_path: Path, monkeypatch) -> None:
    top_path = tmp_path / "complex_demo.parm7"
    traj_path = tmp_path / "complex_demo.nc"
    top_path.write_text("parm\n", encoding="utf-8")
    traj_path.write_text("traj\n", encoding="utf-8")
    monkeypatch.setattr(amberstudio_rmsd.mda, "Universe", lambda *_args, **_kwargs: _build_universe(box_length=40.0))

    node = ScopeLigandPoseRMSD("ligand_pose_rmsd", ligand_selection="(resname LIG) and not name H*", logger=False)
    node.work_dir = tmp_path / "work"
    node.work_dir.mkdir()
    node.input_artifacts = ArtifactContainer(
        "sys", [ComplexProteinLigandTopology(top_path), ComplexProteinLigandTrajectoryNC(traj_path)]
    )
    messages: list[str] = []
    monkeypatch.setattr(node.node_logger, "warning", messages.append)

    result = node._run(cwd=tmp_path, sysname="sys")

    assert len(messages) == 1
    assert "different periodic images in 1 frame(s) (first: 1)" in messages[0]
    # The warning does not correct the frame: its pose RMSD is the box length.
    values = np.loadtxt(Path(result["ScopeLigandPoseRMSDDataFile"]))[:, -1]
    assert values[1] == pytest.approx(40.0, abs=1e-3)
