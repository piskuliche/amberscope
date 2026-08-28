"""DAG injection: attach analysis subgraphs to an existing flow or pipeline.

Public API
----------
``inject_analysis``  -- the injector.
``inject_dual_topology_analysis``, ``dual_topology_ligands`` -- the two-ligand
front for a dual-topology edge, and the ``L01``/``L02`` selection pair it uses.
``InjectionResult``  -- created nodes plus ``{node_id: trial key}`` provenance.
``AnalysisSpec``     -- what to build per ``(target, window)``; composable with ``|``.
``TargetNode``       -- one selected MD / alchemical node.
``production_trials``, ``select_md_nodes``, ``select_lambda_nodes`` -- selectors.
``requires``, ``factory_requirements``, ``ENV_CAPABILITIES`` -- the capability model
that lets ``inject_analysis`` skip factories a target's environment cannot satisfy.
``derives_from``, ``derived_parent`` -- the second-level marker, for analysis nodes
that consume another node's output instead of the trajectory.
``attaches_to_target``, ``is_target_attached`` -- the attachment marker, for factories
whose input the target emits but a ``ScopeStateSlice`` does not forward.
``exchange_trials`` -- production trials that ran with Hamiltonian exchange on.
``KNOWN_LEGS``, ``ENV_BY_LEG``, ``SINGLE_LIGAND_LEGS``, ``env_for_leg``,
``ligands_for_leg``, ``check_leg_ligand_scope``, ``parse_trial_leg`` -- the leg
vocabulary.  Three legs, two environments: ``env_for_leg`` collapses
``binder_src``/``binder_dst`` to ``binder`` (they gate identically), while
``ligands_for_leg`` says *which* ligand each one holds.  These are re-exported from
:mod:`amberscope.injection.legs`, which already declares them public; the package
barrel only makes them visible to ``import *`` and to ``automodapi``.
"""

from .legs import (
    ENV_BY_LEG,
    KNOWN_LEGS,
    SINGLE_LIGAND_LEGS,
    check_leg_ligand_scope,
    env_for_leg,
    ligands_for_leg,
)
from .selectors import (
    ENV_CAPABILITIES,
    KNOWN_ENVIRONMENTS,
    TRIAL_WNID_RE,
    TargetNode,
    exchange_trials,
    parse_trial_leg,
    parse_trial_wnid,
    production_trials,
    select_lambda_nodes,
    select_md_nodes,
)
from .spec import (
    AnalysisSpec,
    BoundFactory,
    LigandTarget,
    SpecFactory,
    attaches_to_target,
    derived_parent,
    derives_from,
    is_per_ligand,
    is_target_attached,
    factory_requirements,
    missing_capabilities,
    per_ligand,
    requires,
)
from .inject import (
    DUAL_TOPOLOGY_LABELS,
    DUAL_TOPOLOGY_LIGAND1,
    DUAL_TOPOLOGY_LIGAND2,
    InjectionResult,
    cbfe_leg_scoped,
    dual_topology_ligands,
    inject_analysis,
    inject_cbfe_analysis,
    inject_dual_topology_analysis,
)

__all__ = (
    "AnalysisSpec",
    "BoundFactory",
    "LigandTarget",
    "SpecFactory",
    "InjectionResult",
    "DUAL_TOPOLOGY_LABELS",
    "DUAL_TOPOLOGY_LIGAND1",
    "DUAL_TOPOLOGY_LIGAND2",
    "cbfe_leg_scoped",
    "dual_topology_ligands",
    "inject_analysis",
    "inject_cbfe_analysis",
    "inject_dual_topology_analysis",
    "TargetNode",
    "TRIAL_WNID_RE",
    "KNOWN_ENVIRONMENTS",
    "ENV_CAPABILITIES",
    "requires",
    "factory_requirements",
    "missing_capabilities",
    "derives_from",
    "derived_parent",
    "attaches_to_target",
    "is_target_attached",
    "per_ligand",
    "is_per_ligand",
    "parse_trial_wnid",
    "parse_trial_leg",
    "production_trials",
    "exchange_trials",
    "select_lambda_nodes",
    "select_md_nodes",
    # -- leg vocabulary, re-exported from `.legs`
    "ENV_BY_LEG",
    "KNOWN_LEGS",
    "SINGLE_LIGAND_LEGS",
    "check_leg_ligand_scope",
    "env_for_leg",
    "ligands_for_leg",
)
