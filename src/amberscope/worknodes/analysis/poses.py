"""Ligand pose RMSD: how far the ligand has moved in the receptor's frame.

amberstudio's ``LigandRMSD`` fits the ligand on itself by default, which removes its
translation and rotation and leaves only the change of its internal shape.  A ligand
that keeps its conformation while sliding out of the pocket scores near zero there.
:class:`ScopeLigandPoseRMSD` answers the other question: each frame is fitted on the
protein, and the ligand RMSD is measured without fitting the ligand.

It is a second node, with its own artifacts, because the trial collector, the report
and the upload list all key on the artifact class: two ``LigandRMSD`` nodes in one
chain would write the same artifact type and could not be told apart downstream.
"""

import warnings
from pathlib import Path
from typing import Any, Optional

import MDAnalysis as mda

from amberstudio.artifacts import BaseStructureReferenceFile, BaseTopologyFile, BaseTrajectoryFile
from amberstudio.worknodes import worknodehelper
from amberstudio.worknodes.analysis.rmsd import BaseMaskedRMSD

from amberscope.artifacts.analysis import ScopeLigandPoseRMSDBlockSummaryCSVFile, ScopeLigandPoseRMSDDataFile
from amberscope.worknodes.analysis.bridges import split_image_frames

__all__ = ("ScopeLigandPoseRMSD",)


@worknodehelper(
    file_exists=True,
    input_artifact_types=(BaseTopologyFile, BaseTrajectoryFile),
    optional_artifact_types=(BaseStructureReferenceFile,),
    output_artifact_types=(ScopeLigandPoseRMSDDataFile, ScopeLigandPoseRMSDBlockSummaryCSVFile),
)
class ScopeLigandPoseRMSD(BaseMaskedRMSD):
    """Ligand RMSD after fitting each frame on the protein.

    Parameters
    ----------
    wnid : str
        Work node id.
    ligand_selection : str, default ``"resname LIG and not name H*"``
        **MDAnalysis** selection of the ligand atoms whose displacement is reported.
        Heavy atoms by default: hydrogens add methyl and hydroxyl rotation, which is
        not a change of pose.
    fit_selection : str, default ``"protein and backbone"``
        **MDAnalysis** selection each frame is superposed on before the ligand RMSD is
        taken.  It must not include the ligand.
    reference_frame : int, default ``0``
        Frame the pose is compared with, unless a ``BaseStructureReferenceFile``
        artifact is supplied.
    *args, **kwargs
        Forwarded to :class:`~amberstudio.worknodes.analysis.rmsd.BaseMaskedRMSD`
        (block averaging, ``analysis_label``, ``logger``).

    Notes
    -----
    The fit uses the stored coordinates, so the ligand and the protein must be in the
    same periodic image in every frame; a trajectory where the engine wrapped one away
    from the other shows a jump of a box length.  The node logs a warning naming the
    affected frames and does not correct them.  The protein fit also folds any
    motion of the fitted atoms into the number: a pose RMSD below the protein RMSD
    of the same frame is not evidence that the ligand moved.

    Examples
    --------
    >>> from amberscope.worknodes import ScopeLigandPoseRMSD
    >>> node = ScopeLigandPoseRMSD("ligand_pose_rmsd_t0")  # doctest: +SKIP
    """

    output_artifact_cls = ScopeLigandPoseRMSDDataFile
    block_summary_artifact_cls = ScopeLigandPoseRMSDBlockSummaryCSVFile
    selection_label: str = "Ligand selection"
    output_label: str = "ligand_pose_rmsd_angstrom"

    def __init__(
        self,
        wnid: str,
        *args,
        ligand_selection: str = "resname LIG and not name H*",
        fit_selection: str = "protein and backbone",
        reference_frame: int = 0,
        analysis_label: Optional[str] = None,
        **kwargs,
    ) -> None:
        super().__init__(
            wnid=wnid,
            *args,
            selection=ligand_selection,
            fit_selection=fit_selection,
            reference_frame=reference_frame,
            analysis_label=analysis_label,
            **kwargs,
        )

    def _run(self, *, cwd: Any, sysname: str, binpath: Any = None, **kwargs: Any) -> Any:
        """Warn about split periodic images, then compute the RMSD as the base node does."""
        self._warn_on_split_images()
        return super()._run(cwd=cwd, sysname=sysname, binpath=binpath, **kwargs)

    def _warn_on_split_images(self) -> None:
        """Log a warning when the ligand and the fitted atoms are stored in different images.

        The fit reads the stored coordinates, so such a frame shows a jump of about a box
        length that is not a change of pose.
        """
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            universe = mda.Universe(
                Path(self.input_artifacts["BaseTopologyFile"]), Path(self.input_artifacts["BaseTrajectoryFile"])
            )
        ligand, fitted = universe.select_atoms(self.selection), universe.select_atoms(self.fit_selection)
        if len(ligand) == 0 or len(fitted) == 0:
            return  # the base node reports an empty selection
        split = split_image_frames(universe.trajectory, ligand, fitted)
        if split:
            self.node_logger.warning(
                f"Ligand and fitted atoms are stored in different periodic images in {len(split)} frame(s) "
                f"(first: {split[0]}). The pose RMSD of those frames includes the image jump; re-image the "
                "trajectory around the complex before analysing it."
            )
