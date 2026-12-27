"""Salt bridges and water bridges between a ligand and its receptor.

Two independent work nodes, both geometric distance criteria evaluated frame by
frame with MDAnalysis:

:class:`ProteinLigandSaltBridgeAnalysis`
    Oppositely charged heavy atoms within a cutoff -- a direct electrostatic
    contact.  Writes
    :class:`~amberscope.artifacts.analysis.ProteinLigandSaltBridgeCSVFile`.
:class:`ProteinLigandWaterBridgeAnalysis`
    A single water oxygen simultaneously close to both ligand and protein -- an
    indirect, water-mediated contact.  Writes
    :class:`~amberscope.artifacts.analysis.ProteinLigandWaterBridgeCSVFile`.

Both are exposed as one preset, ``AnalysisSpec.bridges()`` (2 factories), and both
are ligand-scoped: ``analysis_label`` goes into the output path through
amberstudio's ``labeled_output_path`` so two ligands' tables cannot collide.

**Every selection here is an MDAnalysis selection string, not an Amber mask.**
``"resname LIG and name N*"`` is the vocabulary; ``":1@N*"`` matches zero atoms and
fails at run time, not at DAG-build time.

Both outputs are **event tables**: a frame in which no bridge occurred contributes
no row at all.  That is why
:class:`~amberscope.worknodes.trialcollect.ScopeTrialCollector` densifies their
``count`` metric against the trial's frame axis before averaging, and why their
``distance_angstrom`` column is a *detail* column rather than a metric -- a
distance is undefined on a frame with no bridge, so a mean over it would answer a
different question than its name implies.  The authority on all of that is
:data:`amberscope.analysis.schema.SCHEMAS`; do not restate the columns here.
"""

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
    "PROTEIN_NEGATIVE_SELECTION",
    "PROTEIN_POSITIVE_SELECTION",
    "ProteinLigandSaltBridgeAnalysis",
    "ProteinLigandWaterBridgeAnalysis",
    "split_image_frames",
)


#: Default cationic protein atoms: the charged side-chain nitrogens.  ``HIP`` is Amber's
#: doubly protonated histidine; ``HID`` / ``HIE`` / ``LYN`` are neutral and stay out.
PROTEIN_POSITIVE_SELECTION = (
    "protein and ((resname ARG and name NE NH1 NH2) or (resname LYS and name NZ) or (resname HIP and name ND1 NE2))"
)

#: Default anionic protein atoms: the carboxylate oxygens.  ``ASH`` / ``GLH`` are neutral
#: and stay out.
PROTEIN_NEGATIVE_SELECTION = "protein and ((resname ASP and name OD1 OD2) or (resname GLU and name OE1 OE2))"


def _frame_box(ts: Any) -> Optional[np.ndarray]:
    """Periodic box of one frame, or ``None`` when the frame carries no usable box.

    Passing the box to :func:`~MDAnalysis.lib.distances.distance_array` makes every
    distance a minimum-image one, which is what a wrapped trajectory needs: the engine
    images each water into the primary cell, so the waters nearest the solute are
    usually stored a lattice vector away from it.
    """
    box = getattr(ts, "dimensions", None)
    if box is None:
        return None
    box = np.asarray(box, dtype=float)
    return box if box.shape == (6,) and bool(np.all(box[:3] > 0)) else None


def split_image_frames(frames: Any, ligand_atoms: Any, protein_atoms: Any) -> list[int]:
    """Frames in which the ligand and the protein are stored in different periodic images.

    An analysis that reads raw coordinates -- a contact fingerprint, a fitted RMSD --
    is only right while the two are stored next to each other.  A frame counts as
    split when their closest approach is shorter through the box than without it.
    Frames without a box are never split.
    """
    split: list[int] = []
    for ts in frames:
        box = _frame_box(ts)
        if box is None:
            continue
        direct = distance_array(ligand_atoms.positions, protein_atoms.positions).min()
        imaged = distance_array(ligand_atoms.positions, protein_atoms.positions, box=box).min()
        if direct - imaged > 1e-3:
            split.append(int(ts.frame))
    return split


def _net_charge(group: Any) -> Optional[float]:
    """Net charge of the residues a selection touches, or ``None`` without topology charges."""
    try:
        return float(np.sum(group.residues.atoms.charges))
    except (AttributeError, ValueError):
        return None


class _EmptyAtomGroup:
    """Minimal empty-selection stand-in for optional distance-calculation branches."""

    atoms: list[Any] = []
    positions = np.empty((0, 3), dtype=float)

    def __len__(self) -> int:
        return 0


@worknodehelper(
    file_exists=True,
    input_artifact_types=(BaseTopologyFile, BaseTrajectoryFile),
    output_artifact_types=(ProteinLigandSaltBridgeCSVFile,),
)
class ProteinLigandSaltBridgeAnalysis(BaseSingleWorkNode):
    """Record oppositely charged protein-ligand atom pairs within a cutoff.

    A salt bridge here is geometric: any atom from the protein's positive selection
    within ``distance_cutoff`` of an atom from the ligand's negative selection, or
    vice versa.  Distances are minimum-image ones whenever the trajectory carries a
    box.  There is no angular criterion.

    Which atoms are charged comes from two places.  On the protein, the default
    selections name the charged side-chain atoms (Arg, Lys and Amber's ``HIP``
    nitrogens; Asp and Glu carboxylate oxygens); backbone atoms and chain termini are
    not included.  On the ligand, the selections name candidate atoms and the ligand's
    net charge decides which role is searched: a ligand whose net charge is at least
    ``+ligand_charge_threshold`` is searched as a cation, one at most
    ``-ligand_charge_threshold`` as an anion, and one in between (a neutral ligand,
    and also a zwitterion) is not searched at all, which gives an empty table.

    Parameters
    ----------
    wnid : str
        Work node id.
    protein_positive_selection : str, default :data:`PROTEIN_POSITIVE_SELECTION`
        **MDAnalysis** selection for cationic protein atoms.
    protein_negative_selection : str, default :data:`PROTEIN_NEGATIVE_SELECTION`
        **MDAnalysis** selection for anionic protein atoms.
    ligand_positive_selection : str, optional, default ``"resname LIG and name N*"``
        Candidate cationic ligand atoms.  ``None`` skips the (ligand+, protein-) direction.
    ligand_negative_selection : str, optional, default ``"resname LIG and (name O* or name S*)"``
        Candidate anionic ligand atoms.  ``None`` skips the (ligand-, protein+) direction.
    ligand_charge_threshold : float, optional, default ``0.5``
        Net ligand charge, in units of e, beyond which the ligand counts as an ion.
        ``None`` turns the test off, so both ligand selections are searched whatever
        the ligand's charge; use it for a zwitterion, with selections that name the
        charged groups.  The test is also skipped when the topology has no charges.
    distance_cutoff : float, default ``4.0``
        Heavy-atom distance cutoff, in angstrom.  Must be ``> 0``.
    start, stop : int, optional
        Frame slice bounds.  ``None`` means the whole trajectory.
    step : int, default ``1``
        Frame stride.  Must be ``>= 1``.
    analysis_label : str, optional
        Ligand label, stamped into the output filename.  Set per
        :class:`~amberscope.injection.LigandTarget` by the injector.
    *args, **kwargs
        Forwarded to :class:`~amberstudio.worknodes.BaseSingleWorkNode`.

    Raises
    ------
    ValueError
        If ``distance_cutoff <= 0`` or ``step < 1``.

    See Also
    --------
    ProteinLigandWaterBridgeAnalysis : the water-mediated counterpart.
    amberscope.analysis.schema.SCHEMAS : which output columns are observables.

    Examples
    --------
    >>> from amberscope.injection import AnalysisSpec
    >>> spec = AnalysisSpec.bridges(ligand_selection="resname LIG")
    >>> len(spec)
    2

    Constructed directly, for a hand-wired flow:

    >>> from amberscope.worknodes import ProteinLigandSaltBridgeAnalysis
    >>> node = ProteinLigandSaltBridgeAnalysis(  # doctest: +SKIP
    ...     "salt_bridges_t0", distance_cutoff=4.0, step=2,
    ... )
    """

    def __init__(
        self,
        wnid: str,
        *args,
        protein_positive_selection: str = PROTEIN_POSITIVE_SELECTION,
        protein_negative_selection: str = PROTEIN_NEGATIVE_SELECTION,
        ligand_positive_selection: Optional[str] = "resname LIG and name N*",
        ligand_negative_selection: Optional[str] = "resname LIG and (name O* or name S*)",
        ligand_charge_threshold: Optional[float] = 0.5,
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
        self.ligand_charge_threshold = ligand_charge_threshold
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

        if self.ligand_charge_threshold is not None:
            net_charge = next(
                (
                    charge
                    for charge in (_net_charge(g) for g in (ligand_pos, ligand_neg) if len(g))
                    if charge is not None
                ),
                None,
            )
            if net_charge is not None:
                if net_charge < self.ligand_charge_threshold:
                    ligand_pos = _EmptyAtomGroup()
                if net_charge > -self.ligand_charge_threshold:
                    ligand_neg = _EmptyAtomGroup()
                if len(ligand_pos) == 0 and len(ligand_neg) == 0:
                    self.node_logger.info(
                        f"Ligand net charge is {net_charge:+.2f} e, within {self.ligand_charge_threshold} e of zero: "
                        "no salt bridges searched. Set ligand_charge_threshold=None to search anyway."
                    )

        rows: list[list[Any]] = []
        pair_specs = [
            ("protein_positive", protein_pos, "ligand_negative", ligand_neg),
            ("protein_negative", protein_neg, "ligand_positive", ligand_pos),
        ]
        for ts in universe.trajectory[self.start : self.stop : self.step]:
            for protein_role, protein_group, ligand_role, ligand_group in pair_specs:
                if len(protein_group) == 0 or len(ligand_group) == 0:
                    continue
                distances = distance_array(protein_group.positions, ligand_group.positions, box=_frame_box(ts))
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
    output_artifact_types=(ProteinLigandWaterBridgeCSVFile,),
)
class ProteinLigandWaterBridgeAnalysis(BaseSingleWorkNode):
    """Identify water oxygens that bridge ligand and protein in the same frame.

    A water bridge is one water oxygen that is simultaneously within
    ``ligand_distance_cutoff`` of the ligand and within ``protein_distance_cutoff``
    of the protein, in the same frame.  Distances are minimum-image ones whenever the
    trajectory carries a box, so a water the engine wrapped to the far side of the cell
    is still found next to the solute.  This is the indirect complement to
    :class:`ProteinLigandSaltBridgeAnalysis`: a persistent bridging water is a
    binding-site feature that a direct-contact analysis cannot see at all, and one
    that a desolvation-blind scoring function routinely misses.

    Parameters
    ----------
    wnid : str
        Work node id.
    ligand_selection : str, default ``"resname LIG"``
        **MDAnalysis** selection for the ligand.
    protein_selection : str, default ``"protein"``
        **MDAnalysis** selection for the receptor.
    water_selection : str, default ``"resname WAT HOH H2O TIP3 TIP4 TIP5 SOL"``
        Solvent residue names, covering the usual Amber and GROMACS conventions.
    water_oxygen_selection : str, optional
        Explicit oxygen selection.  ``None`` (the default) derives it as
        ``"(<water_selection>) and (name O or name OW or name OH2)"``, which is
        what makes the bridge one *atom* rather than a whole residue.
    ligand_distance_cutoff : float, default ``3.5``
        Water-oxygen-to-ligand cutoff, in angstrom.  Must be ``> 0``.
    protein_distance_cutoff : float, default ``3.5``
        Water-oxygen-to-protein cutoff, in angstrom.  Must be ``> 0``.
    start, stop : int, optional
        Frame slice bounds.  ``None`` means the whole trajectory.
    step : int, default ``1``
        Frame stride.  Must be ``>= 1``.
    analysis_label : str, optional
        Ligand label, stamped into the output filename.
    *args, **kwargs
        Forwarded to :class:`~amberstudio.worknodes.BaseSingleWorkNode`.

    Raises
    ------
    ValueError
        If either cutoff is ``<= 0``, or ``step < 1``.

    See Also
    --------
    ProteinLigandSaltBridgeAnalysis : the direct-contact counterpart.
    amberscope.analysis.schema.SCHEMAS : which output columns are observables.

    Examples
    --------
    >>> from amberscope.worknodes import ProteinLigandWaterBridgeAnalysis
    >>> node = ProteinLigandWaterBridgeAnalysis(  # doctest: +SKIP
    ...     "water_bridges_t0",
    ...     ligand_distance_cutoff=3.5,
    ...     protein_distance_cutoff=3.5,
    ... )

    Note this node is ``@requires("protein", "ligand", "water")``, so the injector
    gates it out of any environment that lacks one of the three.
    """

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
            box = _frame_box(ts)
            water_positions = water_atoms.positions
            ligand_mins = distance_array(water_positions, ligand_atoms.positions, box=box).min(axis=1)
            # Only waters already next to the ligand need their protein distance.
            for water_idx in np.flatnonzero(ligand_mins <= self.ligand_distance_cutoff):
                water_atom = water_atoms.atoms[int(water_idx)]
                ligand_min = float(ligand_mins[water_idx])
                protein_min = float(
                    distance_array(water_positions[[water_idx]], protein_atoms.positions, box=box).min()
                )
                if protein_min <= self.protein_distance_cutoff:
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
