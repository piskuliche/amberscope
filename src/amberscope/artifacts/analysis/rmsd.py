"""RMSD artifacts that amberscope adds to amberstudio's ligand, protein and binding-site ones.

Column-level detail is declared once, in :data:`amberscope.analysis.schema.SCHEMAS`.
"""

from amberstudio.artifacts.analysis.csvfile import BaseCSVFile
from amberstudio.artifacts.analysis.datfile import BaseRMSDDataFile
from amberstudio.artifacts.artifactsdecorators import fileartifact
from amberstudio.primitives import filepath_t

__all__ = (
    "ScopeLigandPoseRMSDDataFile",
    "ScopeLigandPoseRMSDBlockSummaryCSVFile",
)


@fileartifact
class ScopeLigandPoseRMSDDataFile(BaseRMSDDataFile):
    """RMSD time series of the ligand's pose in the receptor frame.

    Written by :class:`~amberscope.worknodes.analysis.poses.ScopeLigandPoseRMSD` as
    ``scope-ligand-pose-rmsd[_<label>]_<sysname>.dat``.  Each frame is fitted on the protein,
    and the RMSD is then taken over the ligand atoms without fitting them, so the number
    grows when the ligand moves or turns in the pocket.  That is the difference from
    amberstudio's ``LigandRMSDDataFile``, where the ligand is fitted on itself and only
    a change of its internal shape registers.
    """

    prefix: str = "scope-ligand-pose-rmsd"
    suffix: str = ".dat"
    tags: tuple[str, ...] = ("scope", "rmsd", "ligand", "pose")

    def __init__(self, filepath: filepath_t, *args, **kwargs) -> None:
        super().__init__(filepath, *args, prefix=self.prefix, suffix=self.suffix, **kwargs)


@fileartifact
class ScopeLigandPoseRMSDBlockSummaryCSVFile(BaseCSVFile):
    """Block-averaged summary of the ligand pose RMSD, one row per block of frames."""

    prefix: str = "scope-ligand-pose-rmsd-block-summary"
    suffix: str = ".csv"
    tags: tuple[str, ...] = ("scope", "rmsd", "ligand", "pose", "block")

    def __init__(self, filepath: filepath_t, *args, **kwargs) -> None:
        super().__init__(filepath, *args, prefix=self.prefix, suffix=self.suffix, **kwargs)
