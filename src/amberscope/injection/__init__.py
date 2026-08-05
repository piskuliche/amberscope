"""DAG injection: attach analysis subgraphs to an existing flow or pipeline.

Public API
----------
``inject_analysis``  -- the injector.
``InjectionResult``  -- created nodes plus ``{node_id: trial key}`` provenance.
``AnalysisSpec``     -- what to build per ``(target, window)``; composable with ``|``.
``TargetNode``       -- one selected MD / alchemical node.
``production_trials``, ``select_md_nodes``, ``select_lambda_nodes`` -- selectors.
``requires``, ``factory_requirements``, ``ENV_CAPABILITIES`` -- the capability model
that lets ``inject_analysis`` skip factories a target's environment cannot satisfy.
``derives_from``, ``derived_parent`` -- the second-level marker, for analysis nodes
that consume another node's output instead of the trajectory.
"""

from .selectors import (
    ENV_CAPABILITIES,
    KNOWN_ENVIRONMENTS,
    TRIAL_WNID_RE,
    TargetNode,
    parse_trial_wnid,
    production_trials,
    select_lambda_nodes,
    select_md_nodes,
)
from .spec import (
    AnalysisSpec,
    BoundFactory,
    SpecFactory,
    derived_parent,
    derives_from,
    factory_requirements,
    missing_capabilities,
    requires,
)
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
    "ENV_CAPABILITIES",
    "requires",
    "factory_requirements",
    "missing_capabilities",
    "derives_from",
    "derived_parent",
    "parse_trial_wnid",
    "production_trials",
    "select_lambda_nodes",
    "select_md_nodes",
)
