"""amberscope preset flows.

``printflow --module amberscope.flows`` lists them from the CLI.
"""

# `.rerun` is imported before `.trajectoryanalysis` on purpose: the latter pulls
# `close_pipeline_loggers` out of `amberscope.rerun.runner`, which in turn needs
# `ScopeRerunFlow`. The runner defers that import to call time, so the order is
# belt-and-braces rather than load-bearing -- but the cheap ordering keeps the
# cycle impossible even if the deferral is ever "tidied" away.
from .mdanalysis import *  # noqa: F401,F403
from .rerun import *  # noqa: F401,F403
from .trajectoryanalysis import *  # noqa: F401,F403

__all__: tuple[str, ...] = (
    "ScopeMDAnalysisFlow",
    "with_analysis",
    "with_cbfe_analysis",
    "ScopeRerunFlow",
    "build_rerun_sources",
    "rerun_selector",
    "TrajectoryAnalysisFlow",
    "ApoProteinRMSDFlow",
    "LegacyBackupLayoutError",
    "S3TarZekeAnalysisRunner",
    "TarApoProteinRMSDRunner",
    "S3TarApoProteinRMSDRunner",
)
