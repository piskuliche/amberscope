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

from typing import Optional

from amberstudio.artifacts import BaseStructureReferenceFile, BaseTopologyFile, BaseTrajectoryFile
from amberstudio.worknodes import worknodehelper
from amberstudio.worknodes.analysis.rmsd import BaseMaskedRMSD

from amberscope.artifacts.analysis import ScopeLigandPoseRMSDBlockSummaryCSVFile, ScopeLigandPoseRMSDDataFile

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
    from the other shows a jump of a box length.  The protein fit also folds any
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
