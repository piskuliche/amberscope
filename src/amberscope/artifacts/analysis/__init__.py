"""Typed file containers for every analysis output amberscope produces.

Contents, by submodule: ``csvfile`` and ``misc`` hold the classes migrated out of
amberstudio (names, prefixes, suffixes and tags unchanged, deliberately); ``trialsummary``
holds the per-trial aggregation artifacts; ``rem`` the thirteen replica-exchange classes;
``rmsd`` the ligand pose RMSD pair; ``manifest`` the derived ``ScopeAnalysisManifestJSON`` sidecar.

**Importing this package has a side effect**: ``@fileartifact`` registers each class with
``ArtifactRegistry``.  Note that
:class:`~amberscope.artifacts.analysis.misc.WatpocketDrawPDB` is intentionally *not*
decorated -- its ``(prefix, suffix)`` pair is resolved explicitly by
:class:`~amberscope.worknodes.watpocket.Watpocket`, and decorating it would register a
second ``watpocket``-prefixed artifact and change resolution.

Column-level detail belongs in :data:`amberscope.analysis.schema.SCHEMAS`, not in these
docstrings; every class here has an entry, enforced by
``tests/analysis/test_contract.py::test_every_exported_analysis_artifact_has_a_schema``.

See the **Dev Guide**'s ``artifacts`` page for the narrative reference.
"""

from .csvfile import *  # noqa: F401,F403
from .manifest import *  # noqa: F401,F403
from .misc import *  # noqa: F401,F403
from .rem import *  # noqa: F401,F403
from .rmsd import *  # noqa: F401,F403
from .trialsummary import *  # noqa: F401,F403

__all__ = (
    "ScopeAnalysisManifestJSON",
    "ScopeTrialSummaryCSV",
    "ScopeTrialStatsCSV",
    "ScopeTrialReportHTML",
    "ProLIFContactsCSVFile",
    "ContactFrequencySummaryCSVFile",
    "ContactFrequencyBlockSummaryCSVFile",
    "ProteinLigandSaltBridgeCSVFile",
    "ProteinLigandWaterBridgeCSVFile",
    "LigandRotatableBondDihedralsCSVFile",
    "LigandRotatableBondDihedralDiagramsCSVFile",
    "ProLIFLigNetworkHTML",
    "AnalysisReportHTML",
    "ContactBarcodePlotPNG",
    "WatpocketCSVFile",
    "WatpocketDrawPDB",
    "ScopeLigandPoseRMSDDataFile",
    "ScopeLigandPoseRMSDBlockSummaryCSVFile",
    # -- replica-exchange walker diffusion (exchange axis, not the MD frame axis)
    "ScopeREMWalkerTrajectoryCSV",
    "ScopeREMAcceptanceMatrixCSV",
    "ScopeREMDiffusionCSV",
    "ScopeREMOccupancyCSV",
    "ScopeREMExchangeAcceptanceCSV",
    "ScopeREMExchangeFluxCSV",
    "ScopeREMReplicaFlowCSV",
    "ScopeREMRoundTripCSV",
    "ScopeREMTraversalTimeCSV",
    "ScopeREMConvergenceCSV",
    "ScopeREMWalkerDriftCSV",
    "ScopeREMSummaryJSON",
    "ScopeREMReportHTML",
)
