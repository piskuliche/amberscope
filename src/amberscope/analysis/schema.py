"""The single declaration of which analysis-CSV columns are actually observables.

Before this module, nothing in the codebase said which columns of an analysis CSV
mean anything.  Every consumer guessed, and both guessed badly:

* :class:`~amberscope.worknodes.trialcollect.ScopeTrialCollector` promoted *any*
  float-parsable column to a trial metric, so ``acceptor_index`` and
  ``donor_resid`` -- atom identifiers -- were averaged and plotted as if they
  were physical quantities.
* :class:`~amberscope.worknodes.analysis.report.AnalysisHTMLReport` hardcoded its
  titles, axis labels and units as string literals next to each card.

``SCHEMAS`` is now the one place that knows.  It is keyed by artifact class, in
the spirit of ``_TIME_SERIES_DAT_TYPES`` / ``_CSV_TYPES``, and both the collector
and the report read from it.

Counts densify, magnitudes do not
---------------------------------

The rule that keeps trial averages honest:

* A **count** metric is defined for *every* frame.  A frame in which no event
  occurred contributes ``0``, not nothing.  Event tables only contain rows for
  frames where an event happened, so without this the reported mean would be
  conditioned on "frames that had at least one event" and systematically
  over-estimated.  Counts are the only thing an event table may contribute as a
  trial metric.
* A **magnitude** (``distance_angstrom``, ``angle_deg``, ...) is *undefined* for
  a frame with no event -- not zero.  Averaging it answers "mean H-bond distance
  **given that an H-bond exists**", which is a different quantity from the one
  the column name suggests.  Magnitudes are therefore ``detail_columns``: kept in
  the raw CSV, drawn as report detail panels over the events that do exist, and
  never collected as trial metrics.
* An **identifier** (``acceptor_index``, ``water_resid``, ...) is never plotted
  and never aggregated, however numeric it looks.

See :mod:`amberscope.analysis.frames` for the densification primitives.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Optional

from amberstudio.artifacts.analysis import (
    BindingSiteRMSDBlockSummaryCSVFile,
    BindingSiteRMSDDataFile,
    BindingSiteRMSFBlockSummaryCSVFile,
    BindingSiteRMSFCSVFile,
    LigandRMSDBlockSummaryCSVFile,
    LigandRMSDDataFile,
    ProteinLigandHBondBlockSummaryCSVFile,
    ProteinLigandHBondCSVFile,
    ProteinRMSDBlockSummaryCSVFile,
    ProteinRMSDDataFile,
)

from amberscope.artifacts.analysis import (
    ContactFrequencyBlockSummaryCSVFile,
    ContactFrequencySummaryCSVFile,
    LigandRotatableBondDihedralsCSVFile,
    ProLIFContactsCSVFile,
    ProteinLigandSaltBridgeCSVFile,
    ProteinLigandWaterBridgeCSVFile,
    WatpocketCSVFile,
)

__all__ = (
    "AnalysisSchema",
    "Metric",
    "PER_FRAME_COUNT",
    "PER_FRAME_MEAN",
    "PER_FRAME_VALUE",
    "ROW_SCOPE_EVENT",
    "ROW_SCOPE_FRAME",
    "ROW_SCOPE_REDUCTION",
    "SCHEMAS",
    "collectable_metrics",
    "metric_name",
    "schema_for",
)

#: One row per trajectory frame; every column is defined on every frame.
ROW_SCOPE_FRAME = "frame"
#: One row per *event* in a frame; frames with no event have no row at all.
ROW_SCOPE_EVENT = "event"
#: Already reduced over frames (block summaries, occupancy tables). No time axis.
ROW_SCOPE_REDUCTION = "reduction"

#: ``per_frame`` values a :class:`Metric` may declare.
PER_FRAME_VALUE = "value"
PER_FRAME_COUNT = "count"
PER_FRAME_MEAN = "mean"


@dataclass(frozen=True)
class Metric:
    """One quantity worth collecting and plotting.

    Parameters
    ----------
    column : str, optional
        Source column in the artifact's CSV.  ``None`` means "the per-frame row
        count", which is what an event table contributes.
    name : str
        Metric-name suffix.  ``""`` for a whole-file ``.dat`` series, whose
        metric name is just the artifact prefix.
    label : str
        Human-readable axis / title text.
    unit : str
        Physical unit, or ``"count"``.  ``""`` for dimensionless quantities.
    per_frame : str
        How the column reduces onto a frame: ``"value"`` (already one row per
        frame), ``"count"`` (count the rows, zero-filling empty frames), or
        ``"mean"`` (average the rows within a frame).
    """

    column: Optional[str]
    name: str
    label: str
    unit: str
    per_frame: str = PER_FRAME_VALUE

    @property
    def axis_title(self) -> str:
        """Return ``"Label (unit)"``, or just the label when dimensionless."""
        return f"{self.label} ({self.unit})" if self.unit else self.label


@dataclass(frozen=True)
class AnalysisSchema:
    """What one analysis artifact's CSV actually contains.

    Parameters
    ----------
    row_scope : str
        One of :data:`ROW_SCOPE_FRAME`, :data:`ROW_SCOPE_EVENT`,
        :data:`ROW_SCOPE_REDUCTION`.
    metrics : tuple of Metric
        Quantities that are both collected as trial metrics and plotted.
    detail_columns : tuple of str
        Magnitudes kept in the CSV and drawn as report detail panels, but never
        aggregated into a trial metric -- they are undefined on frames with no
        event, so a mean over them answers a conditional question.
    identifier_columns : tuple of str
        Numeric-looking columns that are atom/residue identifiers.  Never
        plotted, never aggregated.
    """

    row_scope: str
    metrics: tuple[Metric, ...] = ()
    detail_columns: tuple[str, ...] = ()
    identifier_columns: tuple[str, ...] = ()


#: Template for the event tables' shared "how many this frame" metric. Every event
#: table declares the same shape and differs only in what it calls the events, so
#: they specialize this with `replace(_COUNT, label=...)` rather than restating it.
_COUNT = Metric(column=None, name="count", label="Count", unit="count", per_frame=PER_FRAME_COUNT)

#: The block-summary / occupancy tables: already reduced over frames, so they
#: carry no time axis and contribute no trial metric.  Declared explicitly so
#: the collector can say "known, deliberately empty" instead of "unknown".
_REDUCTION = AnalysisSchema(row_scope=ROW_SCOPE_REDUCTION)

SCHEMAS: dict[type, AnalysisSchema] = {
    # ------------------------------------------------------------ frame-dense
    LigandRMSDDataFile: AnalysisSchema(
        row_scope=ROW_SCOPE_FRAME,
        metrics=(Metric(column=None, name="", label="Ligand RMSD", unit="Å"),),
    ),
    ProteinRMSDDataFile: AnalysisSchema(
        row_scope=ROW_SCOPE_FRAME,
        metrics=(Metric(column=None, name="", label="Protein RMSD", unit="Å"),),
    ),
    BindingSiteRMSDDataFile: AnalysisSchema(
        row_scope=ROW_SCOPE_FRAME,
        metrics=(Metric(column=None, name="", label="Binding-site RMSD", unit="Å"),),
    ),
    WatpocketCSVFile: AnalysisSchema(
        row_scope=ROW_SCOPE_FRAME,
        metrics=(
            Metric(
                column="water_count",
                name="water_count",
                label="Pocket water count",
                unit="count",
            ),
        ),
        identifier_columns=("water_resids", "resnums"),
    ),
    # ----------------------------------------------------------- event tables
    ProteinLigandHBondCSVFile: AnalysisSchema(
        row_scope=ROW_SCOPE_EVENT,
        metrics=(replace(_COUNT, label="Hydrogen bonds"),),
        detail_columns=("distance_angstrom", "angle_deg"),
        identifier_columns=(
            "donor_index",
            "donor_resid",
            "hydrogen_index",
            "hydrogen_resid",
            "acceptor_index",
            "acceptor_resid",
        ),
    ),
    ProteinLigandSaltBridgeCSVFile: AnalysisSchema(
        row_scope=ROW_SCOPE_EVENT,
        metrics=(replace(_COUNT, label="Salt bridges"),),
        detail_columns=("distance_angstrom",),
        identifier_columns=("protein_index", "protein_resid", "ligand_index", "ligand_resid"),
    ),
    ProteinLigandWaterBridgeCSVFile: AnalysisSchema(
        row_scope=ROW_SCOPE_EVENT,
        metrics=(replace(_COUNT, label="Water bridges"),),
        detail_columns=("ligand_min_distance_angstrom", "protein_min_distance_angstrom"),
        identifier_columns=("water_index", "water_resid"),
    ),
    LigandRotatableBondDihedralsCSVFile: AnalysisSchema(
        # Deliberately no trial metric: a mean over every torsion of a ligand is
        # not a meaningful quantity, and the per-frame *count* is just the number
        # of rotatable bonds, which is constant.  The angles stay a report detail
        # panel.  The collector logs this at INFO rather than dropping it silently.
        row_scope=ROW_SCOPE_EVENT,
        detail_columns=("angle_deg",),
        identifier_columns=("bond_index", "atom1_idx", "atom2_idx", "atom3_idx", "atom4_idx"),
    ),
    ProLIFContactsCSVFile: AnalysisSchema(
        # A wide boolean matrix with a MultiIndex header, not a long event table:
        # pandas flattens it and no column survives as an observable.
        row_scope=ROW_SCOPE_REDUCTION,
    ),
    # ------------------------------------------------------------- reductions
    LigandRMSDBlockSummaryCSVFile: _REDUCTION,
    ProteinRMSDBlockSummaryCSVFile: _REDUCTION,
    BindingSiteRMSDBlockSummaryCSVFile: _REDUCTION,
    BindingSiteRMSFCSVFile: _REDUCTION,
    BindingSiteRMSFBlockSummaryCSVFile: _REDUCTION,
    ProteinLigandHBondBlockSummaryCSVFile: _REDUCTION,
    ContactFrequencySummaryCSVFile: _REDUCTION,
    ContactFrequencyBlockSummaryCSVFile: _REDUCTION,
}


def schema_for(artifact: object) -> Optional[AnalysisSchema]:
    """Return the declared schema for ``artifact``, or ``None`` when undeclared.

    Parameters
    ----------
    artifact : object
        An artifact instance or an artifact class.

    Returns
    -------
    AnalysisSchema or None
        ``None`` means nothing has declared what this artifact's columns mean.
        Callers must treat that as a gap to log, not as "no useful columns".
    """
    artifact_type = artifact if isinstance(artifact, type) else type(artifact)
    for declared_type, schema in SCHEMAS.items():
        if issubclass(artifact_type, declared_type):
            return schema
    return None


def metric_name(prefix: str, metric: Metric) -> str:
    """Return the long-format metric name for ``metric`` under ``prefix``.

    Parameters
    ----------
    prefix : str
        The artifact's filename prefix, e.g. ``"protein-ligand-hbonds"``.
    metric : Metric
        The metric being named.

    Returns
    -------
    str
        ``"<prefix>:<name>"``, or just ``prefix`` when the metric has no
        suffix (a whole-file ``.dat`` series).
    """
    return f"{prefix}:{metric.name}" if metric.name else prefix


def collectable_metrics(artifact: object) -> tuple[Metric, ...]:
    """Return the metrics ``artifact`` may contribute to the trial summary.

    Returns an empty tuple both for artifacts with no declared schema and for
    artifacts whose schema declares no metrics; use :func:`schema_for` to tell
    those two cases apart.
    """
    schema = schema_for(artifact)
    return schema.metrics if schema is not None else ()
