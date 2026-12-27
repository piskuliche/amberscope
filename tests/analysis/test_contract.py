"""The analysis output contract, enforced over every entry in ``SCHEMAS``.

These tests are the enforcement mechanism for the contract described in
:mod:`amberscope.analysis.schema`.  They exist so that adding an analysis
artifact without declaring it -- or declaring it with a unit nobody agreed on,
or without the frame axis every frame-scoped output must carry -- fails loudly
here rather than silently downstream in the collector's every-numeric-column
fallback.
"""

from __future__ import annotations

from dataclasses import FrozenInstanceError

import pytest

import amberscope.artifacts.analysis as analysis_artifacts
from amberscope.analysis.schema import (
    DIALECT_OPAQUE,
    DIALECTS,
    ROLE_AXIS,
    ROLE_METRIC,
    ROLES,
    ROW_SCOPE_EVENT,
    ROW_SCOPE_FRAME,
    ROW_SCOPE_OPAQUE,
    ROW_SCOPE_REDUCTION,
    SCHEMAS,
    UNIT_VOCABULARY,
    AnalysisSchema,
    Column,
    axis_title_for,
    column_for,
    label_for,
    schema_for,
)
from amberscope.artifacts.analysis import (
    LigandRotatableBondDihedralsCSVFile,
    ProLIFContactsCSVFile,
    ProteinLigandSaltBridgeCSVFile,
    ProteinLigandWaterBridgeCSVFile,
    ScopeLigandPoseRMSDDataFile,
    WatpocketCSVFile,
)
from amberstudio.artifacts.analysis import (
    LigandRMSDDataFile,
    ProteinLigandHBondCSVFile,
)

#: Every row scope a schema may declare.
ROW_SCOPES = frozenset({ROW_SCOPE_FRAME, ROW_SCOPE_EVENT, ROW_SCOPE_REDUCTION, ROW_SCOPE_OPAQUE})

#: Scopes that must carry a per-frame axis (contract rule 2).
TIME_SCOPES = frozenset({ROW_SCOPE_FRAME, ROW_SCOPE_EVENT})

#: ``column_name_suffix -> required unit``.  A column that advertises its unit in
#: its name must not contradict itself in its declaration.
#:
#: Matched **longest suffix first** (see :func:`_required_unit`), because the rate
#: units added for the replica-exchange analyses are extensions of existing ones:
#: ``k_up_per_ps`` ends in both ``_per_ps`` and ``_ps``, and only the longer one is
#: the real claim.
UNIT_SUFFIXES: dict[str, str] = {
    "_angstrom": "angstrom",
    "_deg": "deg",
    "_ps": "ps",
    "_ns": "ns",
    "_count": "count",
    "_fraction": "fraction",
    "_percent": "percent",
    "_per_attempt": "per_attempt",
    "_per_ps": "per_ps",
}


def _required_unit(column_name: str) -> str | None:
    """Return the unit ``column_name``'s suffix claims, or ``None`` if it claims none."""
    for suffix in sorted(UNIT_SUFFIXES, key=len, reverse=True):
        if column_name.endswith(suffix):
            return UNIT_SUFFIXES[suffix]
    return None


#: Parametrization over the whole registry, named by artifact class.
SCHEMA_CASES = sorted(SCHEMAS.items(), key=lambda item: item[0].__name__)
SCHEMA_IDS = [artifact_type.__name__ for artifact_type, _ in SCHEMA_CASES]


@pytest.mark.parametrize(("artifact_type", "schema"), SCHEMA_CASES, ids=SCHEMA_IDS)
def test_every_schema_declares_a_known_dialect_and_row_scope(artifact_type: type, schema: AnalysisSchema) -> None:
    """Contract rule 1: a loader dispatches on ``dialect``, never on the suffix."""
    assert schema.dialect in DIALECTS, f"{artifact_type.__name__} declares unknown dialect {schema.dialect!r}"
    assert schema.row_scope in ROW_SCOPES, f"{artifact_type.__name__} declares unknown row_scope {schema.row_scope!r}"
    for column in schema.columns:
        assert column.role in ROLES, f"{artifact_type.__name__}.{column.name} has unknown role {column.role!r}"


@pytest.mark.parametrize(("artifact_type", "schema"), SCHEMA_CASES, ids=SCHEMA_IDS)
def test_frame_and_event_schemas_declare_the_frame_axis(artifact_type: type, schema: AnalysisSchema) -> None:
    """Contract rule 2: ``frame`` and ``time_ps`` are declared axes everywhere.

    This is what lets a generic loader put any two per-frame analysis outputs on
    a shared time axis without knowing which work node produced them.
    """
    if schema.row_scope not in TIME_SCOPES:
        return
    for name in ("frame", "time_ps"):
        column = schema.column(name)
        assert column is not None, f"{artifact_type.__name__} ({schema.row_scope}-scoped) does not declare {name!r}"
        assert column.role == ROLE_AXIS, f"{artifact_type.__name__}.{name} must be role={ROLE_AXIS!r}"
    assert schema.column("time_ps").unit == "ps"  # type: ignore[union-attr]


@pytest.mark.parametrize(("artifact_type", "schema"), SCHEMA_CASES, ids=SCHEMA_IDS)
def test_every_declared_unit_is_in_the_vocabulary(artifact_type: type, schema: AnalysisSchema) -> None:
    """Contract rule 3: units are a closed set, so plotting can key off them."""
    for column in schema.columns:
        assert column.unit == "" or column.unit in UNIT_VOCABULARY, (
            f"{artifact_type.__name__}.{column.name} declares unit {column.unit!r}, which is not in UNIT_VOCABULARY"
        )


@pytest.mark.parametrize(("artifact_type", "schema"), SCHEMA_CASES, ids=SCHEMA_IDS)
def test_unit_suffixed_column_names_agree_with_their_declared_unit(artifact_type: type, schema: AnalysisSchema) -> None:
    """Contract rule 4: ``distance_angstrom`` may not declare ``deg``."""
    for column in schema.columns:
        unit = _required_unit(column.name)
        if unit is None:
            continue
        assert column.unit == unit, (
            f"{artifact_type.__name__}.{column.name} claims unit {unit!r} in its name but declares {column.unit!r}"
        )


@pytest.mark.parametrize(("artifact_type", "schema"), SCHEMA_CASES, ids=SCHEMA_IDS)
def test_metrics_are_consistent_with_declared_columns(artifact_type: type, schema: AnalysisSchema) -> None:
    """Contract rule 5: a metric bound to a column must find that column declared."""
    declared = {column.name for column in schema.columns}
    for metric in schema.metrics:
        if metric.column is None:
            # ``None`` means "the per-frame row count" -- no source column.
            continue
        assert metric.column in declared, (
            f"{artifact_type.__name__} declares metric on column {metric.column!r}, which is not in `columns`"
        )
        column = schema.column(metric.column)
        assert column is not None and column.role == ROLE_METRIC, (
            f"{artifact_type.__name__}.{metric.column} backs a Metric but is not role={ROLE_METRIC!r}"
        )


@pytest.mark.parametrize(("artifact_type", "schema"), SCHEMA_CASES, ids=SCHEMA_IDS)
def test_opaque_schemas_declare_a_content_type_and_no_metrics(artifact_type: type, schema: AnalysisSchema) -> None:
    """Contract rule 6: an opaque artifact is a blob with a MIME type, nothing more."""
    if schema.row_scope != ROW_SCOPE_OPAQUE:
        assert schema.dialect != DIALECT_OPAQUE, (
            f"{artifact_type.__name__} declares the opaque dialect but a tabular row scope"
        )
        return
    assert schema.dialect == DIALECT_OPAQUE
    assert schema.content_type, f"{artifact_type.__name__} is opaque but declares no content_type"
    assert schema.metrics == (), f"{artifact_type.__name__} is opaque and cannot carry metrics"
    assert schema.columns == (), f"{artifact_type.__name__} is opaque and cannot carry columns"


@pytest.mark.parametrize("class_name", sorted(analysis_artifacts.__all__))
def test_every_exported_analysis_artifact_has_a_schema(class_name: str) -> None:
    """Contract rule 8: coverage.

    This is the main enforcement mechanism.  An artifact with no ``SCHEMAS``
    entry does not break the build -- ``ScopeTrialCollector`` falls back to
    promoting every numeric column to a metric, which is the bug
    ATTMOS/amberscope#7 reported.  This test is what makes that gap loud.

    ``WatpocketDrawPDB`` is deliberately not ``@fileartifact``-decorated but is
    still listed in ``__all__``, so it is covered here like any other.
    """
    artifact_type = getattr(analysis_artifacts, class_name)
    assert schema_for(artifact_type) is not None, f"{class_name} has no entry in amberscope.analysis.schema.SCHEMAS"


def test_watpocket_draw_pdb_is_covered_explicitly() -> None:
    """The undecorated artifact is the one most likely to be forgotten."""
    from amberscope.artifacts.analysis import WatpocketDrawPDB

    schema = schema_for(WatpocketDrawPDB)
    assert schema is not None
    assert schema.row_scope == ROW_SCOPE_OPAQUE
    assert schema.content_type == "chemical/x-pdb"


def test_rmsd_dat_classes_resolve_to_the_whitespace_dialect() -> None:
    """``schema_for`` walks ``SCHEMAS`` by ``issubclass``, so ordering matters."""
    from amberstudio.artifacts.analysis import (
        BindingSiteRMSDDataFile,
        ProteinRMSDDataFile,
    )

    from amberscope.analysis.schema import DIALECT_WHITESPACE_DAT

    for artifact_type in (
        LigandRMSDDataFile,
        ScopeLigandPoseRMSDDataFile,
        ProteinRMSDDataFile,
        BindingSiteRMSDDataFile,
    ):
        schema = schema_for(artifact_type)
        assert schema is not None
        assert schema.dialect == DIALECT_WHITESPACE_DAT, (
            f"{artifact_type.__name__} resolved to dialect {schema.dialect!r}; a base class "
            "declared earlier in SCHEMAS is shadowing it"
        )
        assert schema.row_scope == ROW_SCOPE_FRAME


def test_prolif_contacts_resolves_to_the_wide_dialect() -> None:
    from amberscope.analysis.schema import DIALECT_PROLIF_WIDE

    schema = schema_for(ProLIFContactsCSVFile)
    assert schema is not None
    assert schema.dialect == DIALECT_PROLIF_WIDE


def test_no_schema_key_shadows_another() -> None:
    """No entry may be a strict base class of an entry declared after it.

    ``schema_for`` returns the first ``issubclass`` hit in insertion order, so a
    base declared before its subclass would silently swallow the subclass.
    """
    keys = list(SCHEMAS)
    for position, base in enumerate(keys):
        for subclass in keys[position + 1 :]:
            assert not issubclass(subclass, base), (
                f"{subclass.__name__} is a subclass of {base.__name__}, which is declared "
                "earlier in SCHEMAS and would shadow it in schema_for()"
            )


# ------------------------------------------------- backward-compatible surface

#: What ``detail_columns`` / ``identifier_columns`` returned when they were
#: stored fields, for every entry that declared them non-empty.  They are now
#: derived from ``columns`` by role; this pins the refactor.
LEGACY_COLUMN_TUPLES: dict[type, tuple[tuple[str, ...], tuple[str, ...]]] = {
    WatpocketCSVFile: ((), ("water_resids", "resnums")),
    ProteinLigandHBondCSVFile: (
        ("distance_angstrom", "angle_deg"),
        (
            "donor_index",
            "donor_resid",
            "hydrogen_index",
            "hydrogen_resid",
            "acceptor_index",
            "acceptor_resid",
        ),
    ),
    ProteinLigandSaltBridgeCSVFile: (
        ("distance_angstrom",),
        ("protein_index", "protein_resid", "ligand_index", "ligand_resid"),
    ),
    ProteinLigandWaterBridgeCSVFile: (
        ("ligand_min_distance_angstrom", "protein_min_distance_angstrom"),
        ("water_index", "water_resid"),
    ),
    LigandRotatableBondDihedralsCSVFile: (
        ("angle_deg",),
        ("bond_index", "atom1_idx", "atom2_idx", "atom3_idx", "atom4_idx"),
    ),
    ProLIFContactsCSVFile: ((), ()),
}


LEGACY_CASES = sorted(LEGACY_COLUMN_TUPLES.items(), key=lambda item: item[0].__name__)


@pytest.mark.parametrize(
    ("artifact_type", "expected"),
    LEGACY_CASES,
    ids=[artifact_type.__name__ for artifact_type, _ in LEGACY_CASES],
)
def test_detail_and_identifier_columns_survive_the_property_refactor(
    artifact_type: type, expected: tuple[tuple[str, ...], tuple[str, ...]]
) -> None:
    """``detail_columns`` / ``identifier_columns`` are properties now, not fields.

    Their values -- and their order -- must be exactly what the pre-contract
    entries returned for every schema that declared them.
    """
    schema = schema_for(artifact_type)
    assert schema is not None
    assert schema.detail_columns == expected[0]
    assert schema.identifier_columns == expected[1]


@pytest.mark.parametrize(("artifact_type", "schema"), SCHEMA_CASES, ids=SCHEMA_IDS)
def test_derived_column_properties_match_their_roles(artifact_type: type, schema: AnalysisSchema) -> None:
    """The two legacy properties are exactly the role-filtered column names."""
    del artifact_type
    assert schema.detail_columns == tuple(c.name for c in schema.columns if c.role == "detail")
    assert schema.identifier_columns == tuple(c.name for c in schema.columns if c.role == "identifier")
    assert schema.axis_columns == tuple(c.name for c in schema.columns if c.role == ROLE_AXIS)


def test_analysis_schema_is_frozen() -> None:
    """A frozen dataclass is what forces the derived-property design."""
    schema = schema_for(WatpocketCSVFile)
    assert schema is not None
    with pytest.raises(FrozenInstanceError):
        schema.row_scope = ROW_SCOPE_EVENT  # type: ignore[misc]


# -------------------------------------------------------------------- helpers


def test_column_axis_title_appends_the_unit() -> None:
    assert Column("d", unit="angstrom", label="Distance").axis_title == "Distance (angstrom)"
    assert Column("frame", label="Frame", role=ROLE_AXIS).axis_title == "Frame"
    assert Column("bare").axis_title == ""


def test_axis_title_for_falls_back_to_the_primary_metric() -> None:
    assert axis_title_for(LigandRMSDDataFile) == "Ligand RMSD (Å)"
    assert axis_title_for(LigandRMSDDataFile, None) == "Ligand RMSD (Å)"


def test_axis_title_for_named_column() -> None:
    assert axis_title_for(ProteinLigandHBondCSVFile, "distance_angstrom") == "H-bond distance (angstrom)"
    assert axis_title_for(ProteinLigandHBondCSVFile, "time_ps") == "Time (ps)"


def test_axis_title_for_returns_the_default_when_undeclared() -> None:
    assert axis_title_for(ProteinLigandHBondCSVFile, "nope", default="fallback") == "fallback"
    assert axis_title_for(ProLIFContactsCSVFile, default="fallback") == "fallback"
    assert axis_title_for(object, default="fallback") == "fallback"


def test_label_for_returns_the_primary_metric_label() -> None:
    assert label_for(LigandRMSDDataFile) == "Ligand RMSD"
    assert label_for(ProteinLigandHBondCSVFile) == "Hydrogen bonds"
    assert label_for(ProLIFContactsCSVFile, default="none") == "none"
    assert label_for(object, default="none") == "none"


def test_column_for_resolves_by_name() -> None:
    column = column_for(ProteinLigandHBondCSVFile, "angle_deg")
    assert column is not None
    assert column.unit == "deg"
    assert column_for(ProteinLigandHBondCSVFile, "nope") is None
    assert column_for(object, "frame") is None


def test_collected_outputs_declare_no_metrics() -> None:
    """``ScopeTrialSummaryCSV`` must never be re-collectable into itself."""
    from amberscope.artifacts.analysis import ScopeTrialStatsCSV, ScopeTrialSummaryCSV
    from amberscope.worknodes.trialcollect import STATS_HEADER, SUMMARY_HEADER

    summary = schema_for(ScopeTrialSummaryCSV)
    stats = schema_for(ScopeTrialStatsCSV)
    assert summary is not None and stats is not None
    assert summary.metrics == ()
    assert stats.metrics == ()
    assert tuple(c.name for c in summary.columns) == SUMMARY_HEADER
    assert tuple(c.name for c in stats.columns) == STATS_HEADER
