"""Ligand torsion analysis over every detected rotatable bond.

One work node, :class:`LigandRotatableBondDihedrals`, plus the RDKit helpers that
find the rotatable bonds and draw them.  The ligand is converted to an RDKit
molecule once to enumerate non-ring rotatable bonds and to render a labeled 2D
depiction of each; the trajectory is then scanned frame by frame to evaluate the
corresponding dihedral angles.

Two artifacts come out:
:class:`~amberscope.artifacts.analysis.LigandRotatableBondDihedralsCSVFile` (the
per-frame angles) and
:class:`~amberscope.artifacts.analysis.LigandRotatableBondDihedralDiagramsCSVFile`
(one SVG depiction per torsion, embedded directly by the HTML report so a reader
can see *which* bond a density belongs to).

**The selection is an MDAnalysis selection string, not an Amber mask.**
``"resname LIG"``, not ``":1"``.

Two things about the angles are worth knowing before consuming them:

- They are **wrapped to** ``[-180, 180)``, so a rotamer sitting near the boundary
  crosses it constantly.  Drawn as a connected line that produces a spurious
  full-height stroke at every crossing -- exactly obscuring the rotamer transition
  the panel exists to show -- which is why the report and
  :mod:`amberscope.analysis.plot` hand-build a ``mode="markers"`` scatter for this
  one card instead of going through the ``timeseries`` primitive.
- The angles are **magnitudes, not counts**, and
  :class:`~amberscope.worknodes.trialcollect.ScopeTrialCollector` deliberately
  collects nothing from this table.  It is declared in ``_CSV_TYPES`` purely so
  that zero contribution is logged at INFO rather than looking like an oversight.
  :data:`amberscope.analysis.schema.SCHEMAS` is the authority.
"""

from pathlib import Path
from typing import Any, Optional

import logging
import numpy as np
import warnings

from rdkit import Chem
from rdkit.Chem import AllChem
from rdkit.Chem.Draw import rdMolDraw2D


import MDAnalysis as mda
from MDAnalysis.lib.distances import calc_dihedrals

from amberstudio.artifacts import ArtifactContainer, BaseTopologyFile, BaseTrajectoryFile
from amberstudio.primitives import dirpath_t, filepath_t
from amberstudio.worknodes import BaseSingleWorkNode, worknodehelper
from amberstudio.worknodes.analysis.common import labeled_output_path, validate_analysis_label, write_csv_rows

from amberscope.analysis import write_manifest
from amberscope.artifacts.analysis import (
    LigandRotatableBondDihedralDiagramsCSVFile,
    LigandRotatableBondDihedralsCSVFile,
)

__all__ = ("LigandRotatableBondDihedrals",)


def _select_rotatable_neighbor(atom, *, exclude_idx: int):
    """Pick a deterministic neighboring atom to complete a torsion definition."""
    heavy_neighbors = [
        neighbor for neighbor in atom.GetNeighbors() if neighbor.GetIdx() != exclude_idx and neighbor.GetAtomicNum() > 1
    ]
    candidate_neighbors = heavy_neighbors or [
        neighbor for neighbor in atom.GetNeighbors() if neighbor.GetIdx() != exclude_idx
    ]
    if not candidate_neighbors:
        return None
    return sorted(
        candidate_neighbors,
        key=lambda neighbor: (neighbor.GetAtomicNum() == 1, -neighbor.GetDegree(), neighbor.GetIdx()),
    )[0]


def _find_ligand_rotatable_dihedrals(ligand_atoms) -> list[dict[str, Any]]:
    """Identify one four-atom torsion specification for each non-ring ligand bond.

    The detector intentionally tracks a broader set of torsions than classic
    "rotatable bond" chemistry so that formally rigid but conformationally
    informative bonds, such as exocyclic double bonds, are still monitored. Any
    non-ring bond that can be extended to a four-atom dihedral on both sides is
    included once.
    """

    ligand_mol = ligand_atoms.convert_to("RDKIT")
    dihedral_specs: list[dict[str, Any]] = []
    seen_bonds: set[tuple[int, int]] = set()

    for bond in ligand_mol.GetBonds():
        if bond.IsInRing():
            continue
        atom2_idx = int(bond.GetBeginAtomIdx())
        atom3_idx = int(bond.GetEndAtomIdx())
        sorted_idx = sorted((atom2_idx, atom3_idx))
        bond_key = (sorted_idx[0], sorted_idx[1])
        if bond_key in seen_bonds:
            continue
        seen_bonds.add(bond_key)

        atom2 = ligand_mol.GetAtomWithIdx(atom2_idx)
        atom3 = ligand_mol.GetAtomWithIdx(atom3_idx)
        atom1 = _select_rotatable_neighbor(atom2, exclude_idx=atom3_idx)
        atom4 = _select_rotatable_neighbor(atom3, exclude_idx=atom2_idx)
        if atom1 is None or atom4 is None:
            continue

        atom_indices = (atom1.GetIdx(), atom2_idx, atom3_idx, atom4.GetIdx())
        atom_names = tuple(str(ligand_atoms[idx].name) for idx in atom_indices)
        dihedral_specs.append(
            {
                "bond_index": len(dihedral_specs),
                "atom_indices": atom_indices,
                "atom_names": atom_names,
                "bond_atom_indices": (atom2_idx, atom3_idx),
                "bond_label": f"{atom_names[1]}-{atom_names[2]}",
                "torsion_label": "-".join(atom_names),
            }
        )

    return dihedral_specs


def _build_rotatable_bond_diagram_rows(ligand_atoms, dihedral_specs: list[dict[str, Any]]) -> list[list[Any]]:
    """Create atom-labeled SVG depictions for the detected ligand torsions."""

    ligand_mol = Chem.Mol(ligand_atoms.convert_to("RDKIT"))
    AllChem.Compute2DCoords(ligand_mol)  # type: ignore[attr-defined]
    atom_labels = {idx: str(ligand_atoms[idx].name) for idx in range(len(ligand_atoms))}

    rows: list[list[Any]] = []
    for spec in dihedral_specs:
        mol = Chem.Mol(ligand_mol)
        drawer = rdMolDraw2D.MolDraw2DSVG(500, 320)
        draw_options = drawer.drawOptions()
        for atom_idx, atom_name in atom_labels.items():
            draw_options.atomLabels[atom_idx] = atom_name

        bond_atom1_idx, bond_atom2_idx = spec["bond_atom_indices"]
        highlight_bond = mol.GetBondBetweenAtoms(bond_atom1_idx, bond_atom2_idx)
        highlight_bond_indices = [] if highlight_bond is None else [highlight_bond.GetIdx()]
        highlight_atom_indices = list(spec["atom_indices"])
        atom_colors = {idx: (0.95, 0.45, 0.15) for idx in highlight_atom_indices}
        bond_colors = {idx: (0.85, 0.2, 0.2) for idx in highlight_bond_indices}

        drawer.DrawMolecule(
            mol,
            highlightAtoms=highlight_atom_indices,
            highlightBonds=highlight_bond_indices,
            highlightAtomColors=atom_colors,
            highlightBondColors=bond_colors,
        )
        drawer.FinishDrawing()
        svg = drawer.GetDrawingText()
        rows.append(
            [
                int(spec["bond_index"]),
                spec["bond_label"],
                spec["torsion_label"],
                svg,
            ]
        )

    return rows


@worknodehelper(
    file_exists=True,
    input_artifact_types=(BaseTopologyFile, BaseTrajectoryFile),
    output_artifact_types=(
        LigandRotatableBondDihedralsCSVFile,
        LigandRotatableBondDihedralDiagramsCSVFile,
    ),
)
class LigandRotatableBondDihedrals(BaseSingleWorkNode):
    """Measure ligand torsions for every detected rotatable bond.

    The ligand is converted to RDKit once to identify rotatable bonds and to
    build labeled 2D depictions. The trajectory is then scanned frame by frame
    to evaluate the corresponding dihedral angles, yielding one CSV with
    per-frame torsion values and one CSV with SVG depictions used directly by
    the HTML report.

    Torsion identification is deterministic: the two outer atoms of each
    four-atom specification are chosen by a stable ordering over the heavy
    neighbours of the rotatable bond's endpoints, so re-running over the same
    topology names the same torsions.

    Parameters
    ----------
    wnid : str
        Work node id.
    ligand_selection : str, default ``"resname LIG"``
        **MDAnalysis** selection for the ligand.  Not an Amber mask.  Under
        dual-topology injection this is ``"resname L01"`` or ``"resname L02"``.
    start, stop : int, optional
        Frame slice bounds.  ``None`` means the whole trajectory.
    step : int, default ``1``
        Frame stride.  Must be ``>= 1``.
    analysis_label : str, optional
        Ligand label, stamped into both output filenames through amberstudio's
        ``labeled_output_path``.  The injector sets it per
        :class:`~amberscope.injection.LigandTarget`.
    *args, **kwargs
        Forwarded to :class:`~amberstudio.worknodes.BaseSingleWorkNode`.

    Raises
    ------
    ImportError
        If ``rdkit`` is not importable.  Raised from ``__init__``.
    ValueError
        If ``step < 1``, or at run time if the ligand selection matches no atoms.

    Notes
    -----
    Angles are wrapped to ``[-180, 180)``.  The node is ``@requires("ligand")``
    only -- no protein needed -- so unlike contacts and bridges it survives
    environment gating on a ligand-only ``binder`` leg.

    See Also
    --------
    amberscope.analysis.schema.SCHEMAS : which output columns are observables.

    Examples
    --------
    >>> from amberscope.injection import AnalysisSpec
    >>> spec = AnalysisSpec.dihedrals(ligand_selection="resname LIG")
    >>> len(spec)
    1

    >>> from amberscope.worknodes import LigandRotatableBondDihedrals
    >>> node = LigandRotatableBondDihedrals(  # doctest: +SKIP
    ...     "dihedrals_t0", ligand_selection="resname LIG", step=5,
    ... )
    """

    def __init__(
        self,
        wnid: str,
        *args,
        ligand_selection: str = "resname LIG",
        start: Optional[int] = None,
        stop: Optional[int] = None,
        step: int = 1,
        analysis_label: Optional[str] = None,
        **kwargs,
    ) -> None:
        super().__init__(wnid=wnid, *args, **kwargs)
        node_logger = self.node_logger or logging.getLogger(__name__)
        if step < 1:
            err_msg = f"step must be >= 1. Got: {step}"
            node_logger.error(err_msg)
            raise ValueError(err_msg)
        if Chem is None:
            err_msg = "rdkit is not installed. Cannot use this worknode."
            node_logger.error(err_msg)
            raise ImportError(err_msg)

        self.analysis_label = validate_analysis_label(analysis_label)
        self.ligand_selection = ligand_selection
        self.start = start
        self.stop = stop
        self.step = step

    def _run(
        self,
        *,
        cwd: dirpath_t,
        sysname: str,
        binpath: Optional[filepath_t] = None,
        **kwargs,
    ) -> Any:
        out_csv = labeled_output_path(self.work_dir, LigandRotatableBondDihedralsCSVFile, self.analysis_label)
        out_diagram_csv = labeled_output_path(
            self.work_dir, LigandRotatableBondDihedralDiagramsCSVFile, self.analysis_label
        )
        if self.skippable and self._try_and_skip(sysname, out_csv=out_csv, out_diagram_csv=out_diagram_csv):
            return self.output_artifacts  # type: ignore[has-type]

        in_top = Path(self.input_artifacts["BaseTopologyFile"])
        in_trj = Path(self.input_artifacts["BaseTrajectoryFile"])
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            universe = mda.Universe(in_top, in_trj)

        ligand_atoms = universe.select_atoms(self.ligand_selection)
        if len(ligand_atoms) == 0:
            err_msg = f"Ligand selection matched 0 atoms: {self.ligand_selection}"
            self.node_logger.error(err_msg)
            raise ValueError(err_msg)

        dihedral_specs = _find_ligand_rotatable_dihedrals(ligand_atoms)
        diagram_rows = _build_rotatable_bond_diagram_rows(ligand_atoms, dihedral_specs)
        write_csv_rows(out_diagram_csv, ["bond_index", "bond_label", "torsion_label", "svg"], diagram_rows)
        header = [
            "frame",
            "time_ps",
            "bond_index",
            "bond_label",
            "torsion_label",
            "atom1_idx",
            "atom2_idx",
            "atom3_idx",
            "atom4_idx",
            "atom1_name",
            "atom2_name",
            "atom3_name",
            "atom4_name",
            "angle_deg",
        ]
        rows: list[list[Any]] = []
        for ts in universe.trajectory[self.start : self.stop : self.step]:
            for spec in dihedral_specs:
                atom1_idx, atom2_idx, atom3_idx, atom4_idx = spec["atom_indices"]
                dihedral = calc_dihedrals(
                    ligand_atoms.positions[atom1_idx][None, :],
                    ligand_atoms.positions[atom2_idx][None, :],
                    ligand_atoms.positions[atom3_idx][None, :],
                    ligand_atoms.positions[atom4_idx][None, :],
                )[0]
                angle_deg = float(np.rad2deg(dihedral))
                atom1_name, atom2_name, atom3_name, atom4_name = spec["atom_names"]
                rows.append(
                    [
                        int(ts.frame),
                        # Contract rule 6: every float in an analysis output
                        # serializes as `%.6f`. This column was the one producer
                        # writing a bare `repr(float)`, so its `time_ps` text
                        # did not match the identical axis in every sibling CSV.
                        f"{float(ts.time):.6f}",
                        int(spec["bond_index"]),
                        spec["bond_label"],
                        spec["torsion_label"],
                        int(atom1_idx),
                        int(atom2_idx),
                        int(atom3_idx),
                        int(atom4_idx),
                        atom1_name,
                        atom2_name,
                        atom3_name,
                        atom4_name,
                        angle_deg,
                    ]
                )

        write_csv_rows(out_csv, header, rows)
        self.output_artifacts = self.fill_output_artifacts(sysname, out_csv=out_csv, out_diagram_csv=out_diagram_csv)
        return self.output_artifacts

    def _try_and_skip(self, sysname: str, *, out_csv: Path, out_diagram_csv: Path) -> bool:
        if self.skippable:
            try:
                self.output_artifacts = self.fill_output_artifacts(
                    sysname, out_csv=out_csv, out_diagram_csv=out_diagram_csv
                )
                self.node_logger.info(f"Skipped {self.id} WorkNode.")
                return True
            except (FileNotFoundError, ValueError) as exc:
                self.node_logger.debug(f"Can't skip {self.id}. Got: {exc}")
        return False

    def fill_output_artifacts(self, sysname: str, *, out_csv: Path, out_diagram_csv: Path) -> ArtifactContainer:
        """Resolve both dihedral CSVs and describe them in a scope manifest.

        The manifest is *derived* from the artifacts assembled here, so it is
        regenerated on every call -- including the ``_try_and_skip`` call, which
        keeps a completed node skippable.
        """
        if not out_csv.exists():
            err_msg = f"Expected LigandRotatableBondDihedrals output not found: {out_csv}"
            self.node_logger.error(err_msg)
            raise FileNotFoundError(err_msg)
        if not out_diagram_csv.exists():
            err_msg = f"Expected LigandRotatableBondDihedrals diagram output not found: {out_diagram_csv}"
            self.node_logger.error(err_msg)
            raise FileNotFoundError(err_msg)
        artifacts: list[Any] = [
            LigandRotatableBondDihedralsCSVFile(out_csv),
            LigandRotatableBondDihedralDiagramsCSVFile(out_diagram_csv),
        ]
        container = ArtifactContainer(sysname, artifacts)
        write_manifest(self.work_dir, container, sysname=sysname, node_id=self.id)
        return container
