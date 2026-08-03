"""amberscope preset flows.

``printflow --module amberscope.flows`` lists them from the CLI.
"""

from .mdanalysis import *  # noqa: F401,F403
from .trajectoryanalysis import *  # noqa: F401,F403

__all__: tuple[str, ...] = (
    "ScopeMDAnalysisFlow",
    "with_analysis",
    "TrajectoryAnalysisFlow",
    "ApoProteinRMSDFlow",
    "S3TarZekeAnalysisRunner",
    "TarApoProteinRMSDRunner",
    "S3TarApoProteinRMSDRunner",
)
