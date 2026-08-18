"""amberscope: trajectory-analysis worknodes, artifacts, and flows for amberstudio.

Importing this package registers its artifacts and worknodes with
``amberstudio``'s global ``ArtifactRegistry`` / ``WorkNodeRegistryMeta`` as an
import-time metaclass side effect. Artifacts must be imported before worknodes,
because worknode ``@worknodehelper`` declarations reference artifact classes.
"""

from importlib.metadata import PackageNotFoundError, version

try:
    __version__ = version("amberscope")
except PackageNotFoundError:
    __version__ = "0+unknown"

__logging_name__ = "amberscope"

from . import artifacts  # noqa: E402,F401
from . import worknodes  # noqa: E402,F401
from . import flows  # noqa: E402,F401
from . import injection  # noqa: E402,F401
from .injection import (  # noqa: E402,F401
    AnalysisSpec,
    InjectionResult,
    LigandTarget,
    TargetNode,
    inject_analysis,
    inject_cbfe_analysis,
    inject_dual_topology_analysis,
    production_trials,
    select_lambda_nodes,
    select_md_nodes,
)

__all__ = (
    "artifacts",
    "worknodes",
    "flows",
    "injection",
    "AnalysisSpec",
    "InjectionResult",
    "LigandTarget",
    "TargetNode",
    "inject_analysis",
    "inject_cbfe_analysis",
    "inject_dual_topology_analysis",
    "production_trials",
    "select_lambda_nodes",
    "select_md_nodes",
    "__version__",
    "__logging_name__",
)
