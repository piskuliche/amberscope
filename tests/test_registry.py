"""Registry-hygiene tests for the amberstudio -> amberscope split.

The ``WorkNodeRegistryMeta`` and ``ArtifactRegistry`` namespaces are global and
flat across amberstudio + amberscope + ideayacustom, so these tests are the
first line of defence against an import-time crash.
"""

from __future__ import annotations

import importlib

import pytest

import amberscope  # noqa: F401  (import side effect: registers everything)
import amberstudio  # noqa: F401
from amberstudio.artifacts.baseartifact import ArtifactRegistry
from amberstudio.worknodes.baseworknode import WorkNodeRegistryMeta

#: Classes that *moved* out of amberstudio. They keep their original names on
#: purpose, so ``artifactmap.yaml`` and ``create_instance_by_filename``
#: resolution is unchanged. They are exempt from the ``Scope*`` rule.
MOVED_WORKNODES = frozenset(
    {
        "ProteinLigandContacts",
        "ProteinLigandSaltBridgeAnalysis",
        "ProteinLigandWaterBridgeAnalysis",
        "LigandRotatableBondDihedrals",
        "ContactFrequencySummary",
        "ContactBarcodePlot",
        "AnalysisHTMLReport",
        # Moved later, in the same split: watpocket belongs with the analysis
        # package, and ``AnalysisHTMLReport`` already consumes its CSV output.
        "Watpocket",
    }
)

MOVED_ARTIFACTS = frozenset(
    {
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
    }
)

#: Flow-level classes lifted whole-file out of
#: ``ideayacustom.customflows.trajectoryanalysis``. They are plain classes (no
#: registry metaclass), so they are checked by import, not by registry lookup.
MOVED_FLOW_NAMES = (
    "TrajectoryAnalysisFlow",
    "ApoProteinRMSDFlow",
    "S3TarZekeAnalysisRunner",
    "TarApoProteinRMSDRunner",
    "S3TarApoProteinRMSDRunner",
)


def _amberscope_classes(registry: dict[str, type]) -> dict[str, type]:
    return {name: cls for name, cls in registry.items() if (cls.__module__ or "").startswith("amberscope")}


def test_importing_amberstudio_and_amberscope_together_raises_nothing() -> None:
    importlib.import_module("amberstudio")
    importlib.import_module("amberscope")


def test_importing_ideayacustom_alongside_does_not_collide() -> None:
    try:
        importlib.import_module("ideayacustom")
    except ModuleNotFoundError as exc:
        if exc.name != "ideayacustom":
            raise
        pytest.skip("ideayacustom is not installed in this environment")


@pytest.mark.parametrize("moved_name", sorted(MOVED_WORKNODES))
def test_moved_worknode_is_no_longer_importable_from_amberstudio(moved_name: str) -> None:
    amberstudio_worknodes = importlib.import_module("amberstudio.worknodes")
    assert not hasattr(amberstudio_worknodes, moved_name)


@pytest.mark.parametrize("moved_name", sorted(MOVED_ARTIFACTS))
def test_moved_artifact_is_no_longer_importable_from_amberstudio(moved_name: str) -> None:
    amberstudio_artifacts = importlib.import_module("amberstudio.artifacts.analysis")
    assert not hasattr(amberstudio_artifacts, moved_name)


@pytest.mark.parametrize("moved_name", sorted(MOVED_WORKNODES))
def test_moved_worknode_is_owned_by_amberscope(moved_name: str) -> None:
    registered = WorkNodeRegistryMeta._name[moved_name]
    assert (registered.__module__ or "").startswith("amberscope")


@pytest.mark.parametrize("moved_name", sorted(MOVED_ARTIFACTS))
def test_moved_artifact_is_owned_by_amberscope(moved_name: str) -> None:
    registered = ArtifactRegistry.name[moved_name]
    assert (registered.__module__ or "").startswith("amberscope")


def test_every_new_amberscope_worknode_is_scope_prefixed() -> None:
    offenders = sorted(
        name
        for name in _amberscope_classes(WorkNodeRegistryMeta._name)
        if name not in MOVED_WORKNODES and not name.startswith("Scope")
    )
    assert offenders == []


def test_every_new_amberscope_artifact_is_scope_prefixed() -> None:
    offenders = sorted(
        name
        for name in _amberscope_classes(ArtifactRegistry.name)
        if name not in MOVED_ARTIFACTS and not name.startswith("Scope")
    )
    assert offenders == []


def test_every_new_amberscope_artifact_uses_the_scope_prefix_and_tag() -> None:
    problems: list[str] = []
    for name, cls in _amberscope_classes(ArtifactRegistry.name).items():
        if name in MOVED_ARTIFACTS:
            continue
        prefix = str(getattr(cls, "prefix", ""))
        tags = tuple(getattr(cls, "tags", ()))
        if not prefix.startswith("scope-"):
            problems.append(f"{name}: prefix={prefix!r} does not start with 'scope-'")
        if "scope" not in tags:
            problems.append(f"{name}: tags={tags!r} does not contain 'scope'")
    assert problems == []


@pytest.mark.parametrize("moved_name", MOVED_FLOW_NAMES)
def test_moved_flow_is_exported_by_amberscope(moved_name: str) -> None:
    amberscope_flows = importlib.import_module("amberscope.flows")
    assert hasattr(amberscope_flows, moved_name)
    assert moved_name in amberscope_flows.__all__


@pytest.mark.parametrize("moved_name", MOVED_FLOW_NAMES)
def test_moved_flow_is_no_longer_exported_by_ideayacustom(moved_name: str) -> None:
    try:
        customflows = importlib.import_module("ideayacustom.customflows")
    except ModuleNotFoundError as exc:
        if exc.name != "ideayacustom":
            raise
        pytest.skip("ideayacustom is not installed in this environment")
    assert not hasattr(customflows, moved_name)


def test_amberscope_defines_the_expected_new_worknodes() -> None:
    new_names = sorted(name for name in _amberscope_classes(WorkNodeRegistryMeta._name) if name.startswith("Scope"))
    assert new_names == [
        "ScopeREMConvergence",
        "ScopeREMExchangeAcceptance",
        "ScopeREMExchangeFlux",
        "ScopeREMOccupancy",
        "ScopeREMReplicaFlow",
        "ScopeREMReport",
        "ScopeREMRoundTrips",
        "ScopeREMSummary",
        "ScopeREMWalkerDiffusion",
        "ScopeREMWalkerDrift",
        "ScopeREMWalkerTrajectory",
        "ScopeRerunS3AnalysisBackup",
        "ScopeRerunSource",
        "ScopeS3AnalysisBackup",
        "ScopeStateSlice",
        "ScopeTrialCollector",
        "ScopeTrialReport",
    ]


def test_amberscope_defines_the_expected_new_artifacts() -> None:
    new_names = sorted(name for name in _amberscope_classes(ArtifactRegistry.name) if name.startswith("Scope"))
    assert new_names == [
        "ScopeAnalysisManifestJSON",
        "ScopeREMAcceptanceMatrixCSV",
        "ScopeREMConvergenceCSV",
        "ScopeREMDiffusionCSV",
        "ScopeREMExchangeAcceptanceCSV",
        "ScopeREMExchangeFluxCSV",
        "ScopeREMOccupancyCSV",
        "ScopeREMReplicaFlowCSV",
        "ScopeREMReportHTML",
        "ScopeREMRoundTripCSV",
        "ScopeREMSummaryJSON",
        "ScopeREMTraversalTimeCSV",
        "ScopeREMWalkerDriftCSV",
        "ScopeREMWalkerTrajectoryCSV",
        "ScopeTrialReportHTML",
        "ScopeTrialStatsCSV",
        "ScopeTrialSummaryCSV",
    ]
