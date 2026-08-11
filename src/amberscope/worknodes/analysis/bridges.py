from pathlib import Path
from typing import Any, Optional
import warnings

import MDAnalysis as mda
import numpy as np
from MDAnalysis.lib.distances import distance_array

from amberstudio.artifacts import ArtifactContainer, BaseTopologyFile, BaseTrajectoryFile
from amberstudio.primitives import dirpath_t, filepath_t
from amberstudio.worknodes import BaseSingleWorkNode, worknodehelper
from amberstudio.worknodes.analysis.common import labeled_output_path, validate_analysis_label, write_csv_rows

from amberscope.analysis import write_manifest
from amberscope.artifacts.analysis import (
    ProteinLigandSaltBridgeCSVFile,
    ProteinLigandWaterBridgeCSVFile,
)

__all__ = (
    "ProteinLigandSaltBridgeAnalysis",
    "ProteinLigandWaterBridgeAnalysis",
)


class _EmptyAtomGroup:
    """Minimal empty-selection stand-in for optional distance-calculation branches."""

    atoms: list[Any] = []
    positions = np.empty((0, 3), dtype=float)

    def __len__(self) -> int:
        return 0


@worknodehelper(
    file_exists=True,
    input_artifact_types=(BaseTopologyFile, BaseTrajectoryFile),
    output_artifact_types=(ProteinLigandSaltBridgeCSVFile),
)
class ProteinLigandSaltBridgeAnalysis(BaseSingleWorkNode):
    """Record oppositely charged protein-ligand atom pairs within a cutoff."""

    def __init__(
        self,
        wnid: str,
        *args,
        protein_positive_selection: str = "protein and (resname ARG LYS) and not name H*",
        protein_negative_selection: str = "protein and (resname ASP GLU) and not name H*",
        ligand_positive_selection: Optional[str] = "resname LIG and name N*",
        ligand_negative_selection: Optional[str] = "resname LIG and (name O* or name S*)",
        distance_cutoff: float = 4.0,
        start: Optional[int] = None,
        stop: Optional[int] = None,
        step: int = 1,
        analysis_label: Optional[str] = None,
        **kwargs,
    ) -> None:
        super().__init__(wnid=wnid, *args, **kwargs)
        if distance_cutoff <= 0:
            err_msg = f"distance_cutoff must be > 0. Got: {distance_cutoff}"
            self.node_logger.error(err_msg)
            raise ValueError(err_msg)
        if step < 1:
            err_msg = f"step must be >= 1. Got: {step}"
            self.node_logger.error(err_msg)
            raise ValueError(err_msg)
        self.analysis_label = validate_analysis_label(analysis_label)
        self.protein_positive_selection = protein_positive_selection
        self.protein_negative_selection = protein_negative_selection
        self.ligand_positive_selection = ligand_positive_selection
        self.ligand_negative_selection = ligand_negative_selection
        self.distance_cutoff = distance_cutoff
        self.start = start
        self.stop = stop
        self.step = step

    def _run(self, *, cwd: dirpath_t, sysname: str, binpath: Optional[filepath_t] = None, **kwargs) -> Any:
        del cwd, binpath, kwargs
        out_csv = labeled_output_path(self.work_dir, ProteinLigandSaltBridgeCSVFile, self.analysis_label)
        if self.skippable and self._try_and_skip(sysname, out_csv=out_csv):
            return self.output_artifacts  # type: ignore[has-type]

        in_top = Path(self.input_artifacts["BaseTopologyFile"])
        in_trj = Path(self.input_artifacts["BaseTrajectoryFile"])
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            universe = mda.Universe(in_top, in_trj)

        protein_pos = universe.select_atoms(self.protein_positive_selection)
        protein_neg = universe.select_atoms(self.protein_negative_selection)
        ligand_pos = (
            universe.select_atoms(self.ligand_positive_selection)
            if self.ligand_positive_selection is not None
            else _EmptyAtomGroup()
        )
        ligand_neg = (
            universe.select_atoms(self.ligand_negative_selection)
            if self.ligand_negative_selection is not None
            else _EmptyAtomGroup()
        )
        if len(protein_pos) == 0 and len(protein_neg) == 0:
            err_msg = "Protein salt-bridge selections matched 0 atoms."
            self.node_logger.error(err_msg)
            raise ValueError(err_msg)
        if len(ligand_pos) == 0 and len(ligand_neg) == 0:
            err_msg = "Ligand salt-bridge selections matched 0 atoms."
            self.node_logger.error(err_msg)
            raise ValueError(err_msg)

        rows: list[list[Any]] = []
        pair_specs = [
            ("protein_positive", protein_pos, "ligand_negative", ligand_neg),
            ("protein_negative", protein_neg, "ligand_positive", ligand_pos),
        ]
        for ts in universe.trajectory[self.start : self.stop : self.step]:
            for protein_role, protein_group, ligand_role, ligand_group in pair_specs:
                if len(protein_group) == 0 or len(ligand_group) == 0:
                    continue
                distances = distance_array(protein_group.positions, ligand_group.positions)
                protein_indices, ligand_indices = np.where(distances <= self.distance_cutoff)
                for protein_idx, ligand_idx in zip(protein_indices, ligand_indices, strict=False):
                    protein_atom = protein_group.atoms[int(protein_idx)]
                    ligand_atom = ligand_group.atoms[int(ligand_idx)]
                    rows.append(
                        [
                            int(ts.frame),
                            f"{float(getattr(ts, 'time', 0.0)):.6f}",
                            protein_role,
                            protein_atom.index,
                            protein_atom.segid,
                            protein_atom.resid,
                            protein_atom.resname,
                            protein_atom.name,
                            ligand_role,
                            ligand_atom.index,
                            ligand_atom.segid,
                            ligand_atom.resid,
                            ligand_atom.resname,
                            ligand_atom.name,
                            f"{float(distances[int(protein_idx), int(ligand_idx)]):.6f}",
                        ]
                    )

        write_csv_rows(
            out_csv,
            [
                "frame",
                "time_ps",
                "protein_role",
                "protein_index",
                "protein_segid",
                "protein_resid",
                "protein_resname",
                "protein_name",
                "ligand_role",
                "ligand_index",
                "ligand_segid",
                "ligand_resid",
                "ligand_resname",
                "ligand_name",
                "distance_angstrom",
            ],
            rows,
        )
        self.output_artifacts = self.fill_output_artifacts(sysname, out_csv=out_csv)
        return self.output_artifacts

    def _try_and_skip(self, sysname: str, *, out_csv: Path) -> bool:
        if self.skippable:
            try:
                self.output_artifacts = self.fill_output_artifacts(sysname, out_csv=out_csv)
                self.node_logger.info(f"Skipped {self.id} WorkNode.")
                return True
            except (FileNotFoundError, ValueError) as exc:
                self.node_logger.debug(f"Can't skip {self.id}. Got: {exc}")
        return False

    def fill_output_artifacts(self, sysname: str, *, out_csv: Path) -> ArtifactContainer:
        """Resolve the salt-bridge CSV and describe it in a scope manifest.

        The manifest is *derived* from the artifacts assembled here, so it is
        regenerated on every call -- including the ``_try_and_skip`` call, which
        keeps a completed node skippable.
        """
        if not out_csv.exists():
            err_msg = f"Expected ProteinLigandSaltBridgeAnalysis output not found: {out_csv}"
            self.node_logger.error(err_msg)
            raise FileNotFoundError(err_msg)
        artifacts: list[Any] = [ProteinLigandSaltBridgeCSVFile(out_csv)]
        container = ArtifactContainer(sysname, artifacts)
        write_manifest(self.work_dir, container, sysname=sysname, node_id=self.id)
        return container


@worknodehelper(
    file_exists=True,
    input_artifact_types=(BaseTopologyFile, BaseTrajectoryFile),
    output_artifact_types=(ProteinLigandWaterBridgeCSVFile),
)
class ProteinLigandWaterBridgeAnalysis(BaseSingleWorkNode):
    """Identify water oxygens that bridge ligand and protein in the same frame."""

    def __init__(
        self,
        wnid: str,
        *args,
        ligand_selection: str = "resname LIG",
        protein_selection: str = "protein",
        water_selection: str = "resname WAT HOH H2O TIP3 TIP4 TIP5 SOL",
        water_oxygen_selection: Optional[str] = None,
        ligand_distance_cutoff: float = 3.5,
        protein_distance_cutoff: float = 3.5,
        start: Optional[int] = None,
        stop: Optional[int] = None,
        step: int = 1,
        analysis_label: Optional[str] = None,
        **kwargs,
    ) -> None:
        super().__init__(wnid=wnid, *args, **kwargs)
        if ligand_distance_cutoff <= 0 or protein_distance_cutoff <= 0:
            err_msg = "ligand_distance_cutoff and protein_distance_cutoff must be > 0."
            self.node_logger.error(err_msg)
            raise ValueError(err_msg)
        if step < 1:
            err_msg = f"step must be >= 1. Got: {step}"
            self.node_logger.error(err_msg)
            raise ValueError(err_msg)
        self.analysis_label = validate_analysis_label(analysis_label)
        self.ligand_selection = ligand_selection
        self.protein_selection = protein_selection
        self.water_selection = water_selection
        self.water_oxygen_selection = (
            water_oxygen_selection
            if water_oxygen_selection is not None
            else f"({water_selection}) and (name O or name OW or name OH2)"
        )
        self.ligand_distance_cutoff = ligand_distance_cutoff
        self.protein_distance_cutoff = protein_distance_cutoff
        self.start = start
        self.stop = stop
        self.step = step

    def _run(self, *, cwd: dirpath_t, sysname: str, binpath: Optional[filepath_t] = None, **kwargs) -> Any:
        del cwd, binpath, kwargs
        out_csv = labeled_output_path(self.work_dir, ProteinLigandWaterBridgeCSVFile, self.analysis_label)
        if self.skippable and self._try_and_skip(sysname, out_csv=out_csv):
            return self.output_artifacts  # type: ignore[has-type]

        in_top = Path(self.input_artifacts["BaseTopologyFile"])
        in_trj = Path(self.input_artifacts["BaseTrajectoryFile"])
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            universe = mda.Universe(in_top, in_trj)

        ligand_atoms = universe.select_atoms(self.ligand_selection)
        protein_atoms = universe.select_atoms(self.protein_selection)
        water_atoms = universe.select_atoms(self.water_oxygen_selection)
        if len(ligand_atoms) == 0:
            raise ValueError(f"Ligand selection matched 0 atoms: {self.ligand_selection}")
        if len(protein_atoms) == 0:
            raise ValueError(f"Protein selection matched 0 atoms: {self.protein_selection}")
        if len(water_atoms) == 0:
            raise ValueError(f"Water oxygen selection matched 0 atoms: {self.water_oxygen_selection}")

        rows: list[list[Any]] = []
        for ts in universe.trajectory[self.start : self.stop : self.step]:
            ligand_distances = distance_array(water_atoms.positions, ligand_atoms.positions)
            protein_distances = distance_array(water_atoms.positions, protein_atoms.positions)
            for water_idx, water_atom in enumerate(water_atoms.atoms):
                ligand_min = float(np.min(ligand_distances[water_idx]))
                protein_min = float(np.min(protein_distances[water_idx]))
                if ligand_min <= self.ligand_distance_cutoff and protein_min <= self.protein_distance_cutoff:
                    rows.append(
                        [
                            int(ts.frame),
                            f"{float(getattr(ts, 'time', 0.0)):.6f}",
                            water_atom.index,
                            water_atom.segid,
                            water_atom.resid,
                            water_atom.resname,
                            water_atom.name,
                            f"{ligand_min:.6f}",
                            f"{protein_min:.6f}",
                        ]
                    )

        write_csv_rows(
            out_csv,
            [
                "frame",
                "time_ps",
                "water_index",
                "water_segid",
                "water_resid",
                "water_resname",
                "water_name",
                "ligand_min_distance_angstrom",
                "protein_min_distance_angstrom",
            ],
            rows,
        )
        self.output_artifacts = self.fill_output_artifacts(sysname, out_csv=out_csv)
        return self.output_artifacts

    def _try_and_skip(self, sysname: str, *, out_csv: Path) -> bool:
        if self.skippable:
            try:
                self.output_artifacts = self.fill_output_artifacts(sysname, out_csv=out_csv)
                self.node_logger.info(f"Skipped {self.id} WorkNode.")
                return True
            except (FileNotFoundError, ValueError) as exc:
                self.node_logger.debug(f"Can't skip {self.id}. Got: {exc}")
        return False

    def fill_output_artifacts(self, sysname: str, *, out_csv: Path) -> ArtifactContainer:
        """Resolve the water-bridge CSV and describe it in a scope manifest.

        The manifest is *derived* from the artifacts assembled here, so it is
        regenerated on every call -- including the ``_try_and_skip`` call, which
        keeps a completed node skippable.
        """
        if not out_csv.exists():
            err_msg = f"Expected ProteinLigandWaterBridgeAnalysis output not found: {out_csv}"
            self.node_logger.error(err_msg)
            raise FileNotFoundError(err_msg)
        artifacts: list[Any] = [ProteinLigandWaterBridgeCSVFile(out_csv)]
        container = ArtifactContainer(sysname, artifacts)
        write_manifest(self.work_dir, container, sysname=sysname, node_id=self.id)
        return container
