"""DAG injection: attach analysis subgraphs to an existing flow or pipeline.

Public API
----------
``inject_analysis``  -- the injector.
``InjectionResult``  -- created nodes plus ``{node_id: trial key}`` provenance.
``AnalysisSpec``     -- what to build per ``(target, window)``; composable with ``|``.
``TargetNode``       -- one selected MD / alchemical node.
``production_trials``, ``select_md_nodes``, ``select_lambda_nodes`` -- selectors.
"""

from .selectors import (
    KNOWN_ENVIRONMENTS,
    TRIAL_WNID_RE,
    TargetNode,
    parse_trial_wnid,
    production_trials,
    select_lambda_nodes,
    select_md_nodes,
)
from .spec import AnalysisSpec, BoundFactory, SpecFactory
from .inject import InjectionResult, inject_analysis

__all__ = (
    "AnalysisSpec",
    "BoundFactory",
    "SpecFactory",
    "InjectionResult",
    "inject_analysis",
    "TargetNode",
    "TRIAL_WNID_RE",
    "KNOWN_ENVIRONMENTS",
    "parse_trial_wnid",
    "production_trials",
    "select_lambda_nodes",
    "select_md_nodes",
)
