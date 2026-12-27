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
        "ScopeLigandPoseRMSD",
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
        "ScopeResultsH5Payload",
        "ScopeS3AnalysisBackup",
        "ScopeStateSlice",
        "ScopeTrialCollector",
        "ScopeTrialReport",
    ]


def test_amberscope_defines_the_expected_new_artifacts() -> None:
    new_names = sorted(name for name in _amberscope_classes(ArtifactRegistry.name) if name.startswith("Scope"))
    assert new_names == [
        "ScopeAnalysisManifestJSON",
        "ScopeLigandPoseRMSDBlockSummaryCSVFile",
        "ScopeLigandPoseRMSDDataFile",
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


# ---------------------------------------------------------------------------
# ``worknodehelper`` artifact-type arguments must be tuples
# ---------------------------------------------------------------------------

#: The ``worknodehelper`` keyword arguments that take a sequence of artifact classes.
_ARTIFACT_TYPE_KWARGS = ("input_artifact_types", "output_artifact_types", "optional_artifact_types")


def _decorated_amberscope_worknodes() -> dict[str, type]:
    """Every registered amberscope WorkNode that ``worknodehelper`` decorated itself.

    The decorator sets ``worknode_io_contract`` on the class it decorates, so the
    undecorated ``Base*`` classes (which only inherit it, if anything) are excluded.
    """
    return {
        name: cls
        for name, cls in _amberscope_classes(WorkNodeRegistryMeta._name).items()
        if "worknode_io_contract" in vars(cls)
    }


def test_every_amberscope_worknode_io_contract_holds_tuples_of_classes() -> None:
    """A bare class where a tuple belongs (``(Foo)`` instead of ``(Foo,)``) breaks import.

    amberstudio 4e26ef0 made ``worknodehelper`` compute ``worknode_io_contract`` with
    ``tuple(output_artifact_types)`` at class-definition time; a bare artifact class is
    not iterable, so ``import amberscope`` died with ``TypeError: 'ArtifactRegistry'
    object is not iterable`` and every test then failed to collect.  Skipped on an
    amberstudio that predates the contract; the AST test below covers that case.
    """
    decorated = _decorated_amberscope_worknodes()
    if not decorated:
        pytest.skip("the installed amberstudio does not record `worknode_io_contract`")
    for name, cls in decorated.items():
        contract = vars(cls)["worknode_io_contract"]
        for key in ("inputs", "outputs", "optional"):
            value = contract[key]
            assert isinstance(value, tuple), f"{name}.worknode_io_contract[{key!r}] is {type(value).__name__}"
            assert all(isinstance(item, type) for item in value), f"{name}: {key} holds a non-class: {value!r}"


def _bare_parenthesized_artifact_types(source: str) -> list[tuple[int, str]]:
    """Return ``(line, kwarg)`` for every ``*_artifact_types=(Name)`` -- a parenthesized non-tuple."""
    import ast

    lines = source.splitlines(keepends=True)

    def _text_between(start: tuple[int, int], end: tuple[int, int]) -> str:
        (l0, c0), (l1, c1) = start, end
        if l0 == l1:
            return lines[l0 - 1][c0:c1]
        return lines[l0 - 1][c0:] + "".join(lines[l0 : l1 - 1]) + lines[l1 - 1][:c1]

    offenders: list[tuple[int, str]] = []
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, ast.Call):
            continue
        for keyword in node.keywords:
            if keyword.arg not in _ARTIFACT_TYPE_KWARGS:
                continue
            # A bare name is fine when it names a tuple constant (``REPORT_INPUT_TYPES``);
            # it is the bug only when *parenthesized*, which reads as a one-tuple but is not.
            if not isinstance(keyword.value, (ast.Name, ast.Attribute)):
                continue
            prefix = _text_between(
                (keyword.lineno, keyword.col_offset), (keyword.value.lineno, keyword.value.col_offset)
            )
            if prefix.rstrip().endswith("("):
                offenders.append((keyword.value.lineno, keyword.arg))
    return offenders


def test_the_bare_class_detector_catches_the_missing_trailing_comma() -> None:
    assert _bare_parenthesized_artifact_types("f(output_artifact_types=(Foo))") == [(1, "output_artifact_types")]
    assert _bare_parenthesized_artifact_types("f(output_artifact_types=(Foo,))") == []
    assert _bare_parenthesized_artifact_types("f(input_artifact_types=(mod.Foo))") == [(1, "input_artifact_types")]
    assert _bare_parenthesized_artifact_types("f(\n    output_artifact_types=(\n        Foo\n    ),\n)") == [
        (3, "output_artifact_types")
    ]
    # A name bound to a tuple constant is legitimate.
    assert _bare_parenthesized_artifact_types("f(input_artifact_types=REPORT_INPUT_TYPES)") == []


def test_no_amberscope_source_passes_a_bare_class_as_artifact_types() -> None:
    """Source-level twin of the contract test, independent of the amberstudio version."""
    from pathlib import Path

    root = Path(amberscope.__file__).parent
    offenders = [
        f"{path.relative_to(root)}:{line} {kwarg}"
        for path in sorted(root.rglob("*.py"))
        for line, kwarg in _bare_parenthesized_artifact_types(path.read_text(encoding="utf-8"))
    ]
    assert offenders == [], "artifact-type arguments must be tuples (missing trailing comma?):\n" + "\n".join(offenders)
