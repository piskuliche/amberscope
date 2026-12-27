"""The single declaration of what every analysis output physically contains.

Before this module, nothing in the codebase said which columns of an analysis CSV
mean anything.  Every consumer guessed, and both guessed badly:

* :class:`~amberscope.worknodes.trialcollect.ScopeTrialCollector` promoted *any*
  float-parsable column to a trial metric, so ``acceptor_index`` and
  ``donor_resid`` -- atom identifiers -- were averaged and plotted as if they
  were physical quantities.
* :class:`~amberscope.worknodes.analysis.report.AnalysisHTMLReport` hardcoded its
  titles, axis labels and units as string literals next to each card.

``SCHEMAS`` is now the one place that knows.  It is keyed by artifact class, in
the spirit of ``_TIME_SERIES_DAT_TYPES`` / ``_CSV_TYPES``, and every consumer --
the collector, the per-system report, the trial report, and the public
load/plot API -- reads from it.

The output contract
-------------------

Each entry declares four independent things:

1. **How the file is encoded** -- :data:`DIALECT_CSV`,
   :data:`DIALECT_WHITESPACE_DAT`, :data:`DIALECT_PROLIF_WIDE`,
   :data:`DIALECT_OPAQUE`.  A loader needs this and nothing else to open the
   file; it must never sniff the suffix.
2. **What a row means** -- ``row_scope``: one row per frame, one row per event,
   already reduced over frames, or not tabular at all
   (:data:`ROW_SCOPE_OPAQUE`).
3. **What each column is** -- a tuple of :class:`Column`, each carrying a
   ``unit`` drawn from :data:`UNIT_VOCABULARY`, a human ``label``, and a
   ``role`` (:data:`ROLE_AXIS`, :data:`ROLE_METRIC`, :data:`ROLE_DETAIL`,
   :data:`ROLE_IDENTIFIER`).
4. **Which columns are trial observables** -- ``metrics``, unchanged.

Contract rule 2: **every ``frame``- or ``event``-scoped schema declares both
``frame`` and ``time_ps`` as** :data:`ROLE_AXIS` **columns.**  That is what lets
a generic loader put any two analysis outputs on the same time axis without
special-casing the producer.

Contract rule 8: **every artifact class amberscope exports has an entry here.**
An artifact with no entry falls through to the collector's every-numeric-column
auto-discovery, which is the bug ATTMOS/amberscope#7 reported.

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
  the column name suggests.  Magnitudes are therefore :data:`ROLE_DETAIL`: kept
  in the raw file, drawn as report detail panels over the events that do exist,
  and never collected as trial metrics.
* An **identifier** (``acceptor_index``, ``water_resid``, ...) is never plotted
  and never aggregated, however numeric it looks.

See :mod:`amberscope.analysis.frames` for the densification primitives.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from pathlib import Path
from typing import Optional, Union

from amberstudio.worknodes.analysis.common import ANALYSIS_LABEL_SEPARATOR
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
    ScopeLigandPoseRMSDBlockSummaryCSVFile,
    ScopeLigandPoseRMSDDataFile,
    AnalysisReportHTML,
    ContactBarcodePlotPNG,
    ContactFrequencyBlockSummaryCSVFile,
    ContactFrequencySummaryCSVFile,
    LigandRotatableBondDihedralDiagramsCSVFile,
    LigandRotatableBondDihedralsCSVFile,
    ProLIFContactsCSVFile,
    ProLIFLigNetworkHTML,
    ProteinLigandSaltBridgeCSVFile,
    ProteinLigandWaterBridgeCSVFile,
    ScopeAnalysisManifestJSON,
    ScopeREMAcceptanceMatrixCSV,
    ScopeREMConvergenceCSV,
    ScopeREMDiffusionCSV,
    ScopeREMExchangeAcceptanceCSV,
    ScopeREMExchangeFluxCSV,
    ScopeREMOccupancyCSV,
    ScopeREMReplicaFlowCSV,
    ScopeREMReportHTML,
    ScopeREMRoundTripCSV,
    ScopeREMSummaryJSON,
    ScopeREMTraversalTimeCSV,
    ScopeREMWalkerDriftCSV,
    ScopeREMWalkerTrajectoryCSV,
    ScopeTrialReportHTML,
    ScopeTrialStatsCSV,
    ScopeTrialSummaryCSV,
    WatpocketCSVFile,
    WatpocketDrawPDB,
)

__all__ = (
    "AnalysisSchema",
    "Column",
    "DIALECT_CSV",
    "DIALECT_OPAQUE",
    "DIALECT_PROLIF_WIDE",
    "DIALECT_WHITESPACE_DAT",
    "DIALECT_WIDE_MATRIX",
    "DIALECTS",
    "Metric",
    "PER_FRAME_COUNT",
    "PER_FRAME_MEAN",
    "PER_FRAME_VALUE",
    "ROLE_AXIS",
    "ROLE_DETAIL",
    "ROLE_IDENTIFIER",
    "ROLE_METRIC",
    "ROLES",
    "ROW_SCOPE_EVENT",
    "ROW_SCOPE_FRAME",
    "ROW_SCOPE_OPAQUE",
    "ROW_SCOPE_REDUCTION",
    "SCHEMAS",
    "ANALYSIS_LABEL_SEPARATOR",
    "UNIT_VOCABULARY",
    "analysis_label_for",
    "axis_title_for",
    "collectable_metrics",
    "column_for",
    "label_for",
    "labeled_prefix",
    "metric_name",
    "schema_for",
    "split_labeled_metric",
)

# --------------------------------------------------------------------- dialects

#: Plain comma-separated values with a single header row.
DIALECT_CSV = "csv"
#: ``#``-commented, whitespace-separated ``frame time_ps value`` (amberstudio RMSD ``.dat``).
DIALECT_WHITESPACE_DAT = "dat"
#: ProLIF's wide boolean matrix: ``pd.read_csv(header=[0, 1, 2, 3], index_col=0)``.
DIALECT_PROLIF_WIDE = "prolif-wide"
#: A wide matrix with **one** header row and a leading index column:
#: ``pd.read_csv(header=0, index_col=0)``.  The replica-exchange walker trajectory and
#: acceptance matrix, whose columns are the walkers/windows of that particular run.
#:
#: Deliberately distinct from :data:`DIALECT_PROLIF_WIDE`, which hardcodes four header
#: levels.  Read that way a single-header matrix does **not** raise: it parses, consuming
#: the leading data rows as extra header levels, and returns a MultiIndex frame of nonsense
#: with those rows gone.  The hazard is therefore silently wrong data reaching a caller,
#: not a ``None`` the caller could check for.  Two wide formats are not one dialect just
#: because both are wide.
DIALECT_WIDE_MATRIX = "wide-matrix"
#: Not tabular at all -- an image, an HTML document, a PDB.  See ``content_type``.
DIALECT_OPAQUE = "opaque"

#: Every dialect a schema may declare.
DIALECTS: frozenset[str] = frozenset(
    {DIALECT_CSV, DIALECT_WHITESPACE_DAT, DIALECT_PROLIF_WIDE, DIALECT_WIDE_MATRIX, DIALECT_OPAQUE}
)

# ------------------------------------------------------------------ row scopes

#: One row per trajectory frame; every column is defined on every frame.
ROW_SCOPE_FRAME = "frame"
#: One row per *event* in a frame; frames with no event have no row at all.
ROW_SCOPE_EVENT = "event"
#: Already reduced over frames (block summaries, occupancy tables). No time axis.
ROW_SCOPE_REDUCTION = "reduction"
#: No rows at all: the artifact is an image, a document or a structure file.
ROW_SCOPE_OPAQUE = "opaque"

# ----------------------------------------------------------------- column roles

#: The quantity the file exists to report.
ROLE_METRIC = "metric"
#: A real measurement that is nonetheless never aggregated into a trial metric.
ROLE_DETAIL = "detail"
#: An atom / residue / block index.  Never plotted, never aggregated.
ROLE_IDENTIFIER = "identifier"
#: The independent variable -- ``frame`` and ``time_ps``, and their reduction analogues.
ROLE_AXIS = "axis"

#: Every role a :class:`Column` may declare.
ROLES: frozenset[str] = frozenset({ROLE_METRIC, ROLE_DETAIL, ROLE_IDENTIFIER, ROLE_AXIS})

#: The closed set of units a :class:`Column` may declare.  Keeping it closed is
#: what lets a plotting layer decide axis formatting from the unit alone, and
#: what makes "``*_angstrom`` declares ``angstrom``" a checkable invariant.
UNIT_VOCABULARY: frozenset[str] = frozenset(
    {
        "angstrom",
        "deg",
        "ps",
        "ns",
        "count",
        "fraction",
        "percent",
        "kcal_per_mol",
        # Rate constants from the replica-exchange analyses (`analysis/rem.py`). A
        # first-order rate is 1/time, which none of the units above can express.
        # `per_attempt` is the default: `exchange_flux(exchange_interval=1.0)` reports
        # per exchange attempt, and only a caller who knows the physical interval can
        # ask for `per_ps`.
        "per_attempt",
        "per_ps",
        # A *duration* on the exchange axis, as opposed to a rate. A traversal time is
        # counted in exchange attempts unless the caller supplied a physical interval,
        # and `ps` would be a false claim about which of those happened.
        "attempt",
    }
)

#: ``per_frame`` values a :class:`Metric` may declare.
PER_FRAME_VALUE = "value"
PER_FRAME_COUNT = "count"
PER_FRAME_MEAN = "mean"


@dataclass(frozen=True)
class Column:
    """One column of an analysis output.

    Parameters
    ----------
    name : str
        The column's name exactly as it appears in the file's header.
    unit : str, default ""
        A member of :data:`UNIT_VOCABULARY`, or ``""`` for a dimensionless or
        non-numeric column.
    label : str, default ""
        Human-readable text for an axis or a legend entry.
    role : str, default ROLE_DETAIL
        One of :data:`ROLE_AXIS`, :data:`ROLE_METRIC`, :data:`ROLE_DETAIL`,
        :data:`ROLE_IDENTIFIER`.

    Examples
    --------
    >>> Column("distance_angstrom", unit="angstrom", label="Distance").axis_title
    'Distance (angstrom)'
    >>> Column("frame", label="Frame", role=ROLE_AXIS).axis_title
    'Frame'
    """

    name: str
    unit: str = ""
    label: str = ""
    role: str = ROLE_DETAIL

    @property
    def axis_title(self) -> str:
        """Return ``"Label (unit)"``, or just the label when dimensionless."""
        return f"{self.label} ({self.unit})" if self.unit else self.label


@dataclass(frozen=True)
class Metric:
    """One quantity worth collecting *and* plotting as a trial observable.

    Parameters
    ----------
    column : str, optional
        Source column in the artifact's file.  ``None`` means "the per-frame row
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
    """What one analysis artifact actually contains.

    Parameters
    ----------
    row_scope : str
        One of :data:`ROW_SCOPE_FRAME`, :data:`ROW_SCOPE_EVENT`,
        :data:`ROW_SCOPE_REDUCTION`, :data:`ROW_SCOPE_OPAQUE`.
    metrics : tuple of Metric
        Quantities that are both collected as trial metrics and plotted.
    dialect : str, default DIALECT_CSV
        How the file is physically encoded.  A loader dispatches on this, never
        on the filename suffix.
    columns : tuple of Column
        Every column the file carries that anything downstream cares about, in
        file order where that is knowable.
    content_type : str, optional
        MIME-ish type for a :data:`DIALECT_OPAQUE` artifact, e.g. ``"text/html"``,
        ``"image/png"``, ``"chemical/x-pdb"``.  ``None`` for tabular artifacts.

    Notes
    -----
    ``detail_columns`` and ``identifier_columns`` are **derived** from
    ``columns`` rather than stored.  They were fields before the output contract
    landed and remain part of the public surface, so existing callers keep
    working; declaring a column's ``role`` is now the only way to populate them.
    """

    row_scope: str
    metrics: tuple[Metric, ...] = ()
    dialect: str = DIALECT_CSV
    columns: tuple[Column, ...] = ()
    content_type: Optional[str] = None

    @property
    def detail_columns(self) -> tuple[str, ...]:
        """Names of the :data:`ROLE_DETAIL` columns, in declaration order.

        Magnitudes kept in the file and drawn as report detail panels, but never
        aggregated into a trial metric -- they are undefined on frames with no
        event, so a mean over them answers a conditional question.
        """
        return tuple(column.name for column in self.columns if column.role == ROLE_DETAIL)

    @property
    def identifier_columns(self) -> tuple[str, ...]:
        """Names of the :data:`ROLE_IDENTIFIER` columns, in declaration order.

        Numeric-looking columns that are atom / residue / block identifiers.
        Never plotted, never aggregated.
        """
        return tuple(column.name for column in self.columns if column.role == ROLE_IDENTIFIER)

    @property
    def axis_columns(self) -> tuple[str, ...]:
        """Names of the :data:`ROLE_AXIS` columns, in declaration order."""
        return tuple(column.name for column in self.columns if column.role == ROLE_AXIS)

    def column(self, name: str) -> Optional[Column]:
        """Return the declared :class:`Column` called ``name``, or ``None``."""
        for column in self.columns:
            if column.name == name:
                return column
        return None


# --------------------------------------------------------- shared declarations

#: Template for the event tables' shared "how many this frame" metric. Every event
#: table declares the same shape and differs only in what it calls the events, so
#: they specialize this with `replace(_COUNT, label=...)` rather than restating it.
_COUNT = Metric(column=None, name="count", label="Count", unit="count", per_frame=PER_FRAME_COUNT)

#: Contract rule 2: every frame- or event-scoped output carries these two, so a
#: loader can put any pair of analysis outputs on one time axis.
_FRAME_AXIS: tuple[Column, ...] = (
    Column("frame", unit="", label="Frame", role=ROLE_AXIS),
    Column("time_ps", unit="ps", label="Time", role=ROLE_AXIS),
)

#: The value column of a whitespace ``.dat`` series.  The file has no header, so
#: this name is a convention the readers agree on rather than something parsed.
_DAT_VALUE = "value"


def _dat_series(label: str) -> AnalysisSchema:
    """Return the schema for a ``frame time_ps value`` RMSD-style ``.dat``."""
    return AnalysisSchema(
        row_scope=ROW_SCOPE_FRAME,
        metrics=(Metric(column=None, name="", label=label, unit="Å"),),
        dialect=DIALECT_WHITESPACE_DAT,
        columns=_FRAME_AXIS + (Column(_DAT_VALUE, unit="angstrom", label=label, role=ROLE_METRIC),),
    )


#: Columns shared by every ``scalar_block_summary_rows`` table.  ``block_mean`` /
#: ``mean`` / the CI bounds carry the *summarised* quantity's unit, so they are
#: supplied per artifact rather than baked in here.
_BLOCK_SUMMARY_KEYS: tuple[Column, ...] = (
    Column("metric", unit="", label="Metric", role=ROLE_IDENTIFIER),
    Column("block_index", unit="", label="Block", role=ROLE_AXIS),
    Column("block_start_frame", unit="", label="Block start frame", role=ROLE_IDENTIFIER),
    Column("block_end_frame", unit="", label="Block end frame", role=ROLE_IDENTIFIER),
    Column("block_n_samples", unit="count", label="Frames in block", role=ROLE_IDENTIFIER),
    Column("n_blocks", unit="count", label="Blocks", role=ROLE_IDENTIFIER),
    Column("n_samples_used", unit="count", label="Frames used", role=ROLE_IDENTIFIER),
    Column("confidence_level", unit="fraction", label="Confidence level", role=ROLE_IDENTIFIER),
)


def _block_summary(label: str, unit: str) -> AnalysisSchema:
    """Return the schema for a scalar block-convergence summary table.

    Parameters
    ----------
    label : str
        Human name of the summarised quantity, e.g. ``"Ligand RMSD"``.
    unit : str
        Its unit, from :data:`UNIT_VOCABULARY`.
    """
    return AnalysisSchema(
        row_scope=ROW_SCOPE_REDUCTION,
        columns=_BLOCK_SUMMARY_KEYS
        + (
            Column("block_mean", unit=unit, label=f"{label} (block mean)", role=ROLE_METRIC),
            Column("mean", unit=unit, label=f"{label} (mean of blocks)", role=ROLE_METRIC),
            Column("sd_block_means", unit=unit, label="SD of block means", role=ROLE_METRIC),
            Column("sem_block_means", unit=unit, label="SEM of block means", role=ROLE_METRIC),
            Column("t_critical", unit="", label="t critical", role=ROLE_IDENTIFIER),
            Column("ci_low", unit=unit, label="CI low", role=ROLE_METRIC),
            Column("ci_high", unit=unit, label="CI high", role=ROLE_METRIC),
        ),
    )


#: The contact tables' shared descriptive key.  ``contact_label`` is the
#: categorical axis both the occupancy bar chart and the stability heatmap use.
_CONTACT_KEYS: tuple[Column, ...] = (
    Column("ligand", unit="", label="Ligand residue", role=ROLE_IDENTIFIER),
    Column("protein", unit="", label="Protein residue", role=ROLE_IDENTIFIER),
    Column("interaction", unit="", label="Interaction type", role=ROLE_IDENTIFIER),
    Column("atoms", unit="", label="Atoms", role=ROLE_IDENTIFIER),
    Column("contact_label", unit="", label="Contact", role=ROLE_AXIS),
)

#: The RMSF tables' shared residue/atom key.  ``resid`` is the sequence axis the
#: binding-site RMSF bar chart is ordered by -- sorting by magnitude instead
#: scrambles exactly the structure that makes a flexible loop legible.
_RMSF_KEYS: tuple[Column, ...] = (
    Column("segid", unit="", label="Segment", role=ROLE_IDENTIFIER),
    Column("resid", unit="", label="Residue", role=ROLE_AXIS),
    Column("resname", unit="", label="Residue name", role=ROLE_IDENTIFIER),
    Column("atom_name", unit="", label="Atom name", role=ROLE_IDENTIFIER),
    Column("atom_index", unit="", label="Atom index", role=ROLE_IDENTIFIER),
)


SCHEMAS: dict[type, AnalysisSchema] = {
    # ------------------------------------------------------------ frame-dense
    LigandRMSDDataFile: _dat_series("Ligand RMSD"),
    ScopeLigandPoseRMSDDataFile: _dat_series("Ligand pose RMSD"),
    ProteinRMSDDataFile: _dat_series("Protein RMSD"),
    BindingSiteRMSDDataFile: _dat_series("Binding-site RMSD"),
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
        columns=_FRAME_AXIS
        + (
            Column("water_count", unit="count", label="Pocket water count", role=ROLE_METRIC),
            Column("water_resids", unit="", label="Water residue ids", role=ROLE_IDENTIFIER),
            Column("resnums", unit="", label="Pocket residue numbers", role=ROLE_IDENTIFIER),
        ),
    ),
    # ----------------------------------------------------------- event tables
    ProteinLigandHBondCSVFile: AnalysisSchema(
        row_scope=ROW_SCOPE_EVENT,
        metrics=(replace(_COUNT, label="Hydrogen bonds"),),
        columns=_FRAME_AXIS
        + (
            Column("distance_angstrom", unit="angstrom", label="H-bond distance", role=ROLE_DETAIL),
            Column("angle_deg", unit="deg", label="H-bond angle", role=ROLE_DETAIL),
            Column("donor_index", unit="", label="Donor atom index", role=ROLE_IDENTIFIER),
            Column("donor_resid", unit="", label="Donor residue", role=ROLE_IDENTIFIER),
            Column("hydrogen_index", unit="", label="Hydrogen atom index", role=ROLE_IDENTIFIER),
            Column("hydrogen_resid", unit="", label="Hydrogen residue", role=ROLE_IDENTIFIER),
            Column("acceptor_index", unit="", label="Acceptor atom index", role=ROLE_IDENTIFIER),
            Column("acceptor_resid", unit="", label="Acceptor residue", role=ROLE_IDENTIFIER),
        ),
    ),
    ProteinLigandSaltBridgeCSVFile: AnalysisSchema(
        row_scope=ROW_SCOPE_EVENT,
        metrics=(replace(_COUNT, label="Salt bridges"),),
        columns=_FRAME_AXIS
        + (
            Column("distance_angstrom", unit="angstrom", label="Salt-bridge distance", role=ROLE_DETAIL),
            Column("protein_index", unit="", label="Protein atom index", role=ROLE_IDENTIFIER),
            Column("protein_resid", unit="", label="Protein residue", role=ROLE_IDENTIFIER),
            Column("ligand_index", unit="", label="Ligand atom index", role=ROLE_IDENTIFIER),
            Column("ligand_resid", unit="", label="Ligand residue", role=ROLE_IDENTIFIER),
        ),
    ),
    ProteinLigandWaterBridgeCSVFile: AnalysisSchema(
        row_scope=ROW_SCOPE_EVENT,
        metrics=(replace(_COUNT, label="Water bridges"),),
        columns=_FRAME_AXIS
        + (
            Column(
                "ligand_min_distance_angstrom",
                unit="angstrom",
                label="Water-ligand min distance",
                role=ROLE_DETAIL,
            ),
            Column(
                "protein_min_distance_angstrom",
                unit="angstrom",
                label="Water-protein min distance",
                role=ROLE_DETAIL,
            ),
            Column("water_index", unit="", label="Water atom index", role=ROLE_IDENTIFIER),
            Column("water_resid", unit="", label="Water residue", role=ROLE_IDENTIFIER),
        ),
    ),
    LigandRotatableBondDihedralsCSVFile: AnalysisSchema(
        # Deliberately no trial metric: a mean over every torsion of a ligand is
        # not a meaningful quantity, and the per-frame *count* is just the number
        # of rotatable bonds, which is constant.  The angles stay a report detail
        # panel.  The collector logs this at INFO rather than dropping it silently.
        row_scope=ROW_SCOPE_EVENT,
        columns=_FRAME_AXIS
        + (
            Column("angle_deg", unit="deg", label="Torsion angle", role=ROLE_DETAIL),
            Column("bond_index", unit="", label="Rotatable bond index", role=ROLE_IDENTIFIER),
            Column("atom1_idx", unit="", label="Atom 1 index", role=ROLE_IDENTIFIER),
            Column("atom2_idx", unit="", label="Atom 2 index", role=ROLE_IDENTIFIER),
            Column("atom3_idx", unit="", label="Atom 3 index", role=ROLE_IDENTIFIER),
            Column("atom4_idx", unit="", label="Atom 4 index", role=ROLE_IDENTIFIER),
        ),
    ),
    ProLIFContactsCSVFile: AnalysisSchema(
        # A wide boolean matrix with a four-level MultiIndex header, not a long
        # event table: pandas flattens it and no flat column name survives, so
        # `columns` is deliberately empty and the dialect carries the meaning.
        row_scope=ROW_SCOPE_REDUCTION,
        dialect=DIALECT_PROLIF_WIDE,
    ),
    # ------------------------------------------------------------- reductions
    LigandRMSDBlockSummaryCSVFile: _block_summary("Ligand RMSD", "angstrom"),
    ScopeLigandPoseRMSDBlockSummaryCSVFile: _block_summary("Ligand pose RMSD", "angstrom"),
    ProteinRMSDBlockSummaryCSVFile: _block_summary("Protein RMSD", "angstrom"),
    BindingSiteRMSDBlockSummaryCSVFile: _block_summary("Binding-site RMSD", "angstrom"),
    ProteinLigandHBondBlockSummaryCSVFile: _block_summary("Hydrogen bonds", "count"),
    BindingSiteRMSFCSVFile: AnalysisSchema(
        row_scope=ROW_SCOPE_REDUCTION,
        columns=_RMSF_KEYS
        + (
            Column("n_atoms", unit="count", label="Atoms in residue", role=ROLE_IDENTIFIER),
            Column("rmsf_angstrom", unit="angstrom", label="RMSF", role=ROLE_METRIC),
        ),
    ),
    BindingSiteRMSFBlockSummaryCSVFile: AnalysisSchema(
        row_scope=ROW_SCOPE_REDUCTION,
        columns=_RMSF_KEYS
        + (
            Column("block_index", unit="", label="Block", role=ROLE_AXIS),
            Column("block_start_frame", unit="", label="Block start frame", role=ROLE_IDENTIFIER),
            Column("block_end_frame", unit="", label="Block end frame", role=ROLE_IDENTIFIER),
            Column("block_n_samples", unit="count", label="Frames in block", role=ROLE_IDENTIFIER),
            Column("block_mean", unit="angstrom", label="RMSF (block mean)", role=ROLE_METRIC),
            Column("mean", unit="angstrom", label="RMSF (mean of blocks)", role=ROLE_METRIC),
            Column("sd_block_means", unit="angstrom", label="SD of block means", role=ROLE_METRIC),
            Column("sem_block_means", unit="angstrom", label="SEM of block means", role=ROLE_METRIC),
            Column("ci_low", unit="angstrom", label="CI low", role=ROLE_METRIC),
            Column("ci_high", unit="angstrom", label="CI high", role=ROLE_METRIC),
        ),
    ),
    ContactFrequencySummaryCSVFile: AnalysisSchema(
        row_scope=ROW_SCOPE_REDUCTION,
        columns=_CONTACT_KEYS
        + (
            Column("n_frames", unit="count", label="Frames present", role=ROLE_IDENTIFIER),
            Column("occupancy_fraction", unit="fraction", label="Occupancy", role=ROLE_METRIC),
            Column("occupancy_percent", unit="percent", label="Occupancy", role=ROLE_METRIC),
        ),
    ),
    ContactFrequencyBlockSummaryCSVFile: AnalysisSchema(
        row_scope=ROW_SCOPE_REDUCTION,
        columns=_CONTACT_KEYS
        + (
            Column("block_index", unit="", label="Block", role=ROLE_AXIS),
            Column("block_start_frame", unit="", label="Block start frame", role=ROLE_IDENTIFIER),
            Column("block_end_frame", unit="", label="Block end frame", role=ROLE_IDENTIFIER),
            Column("block_n_samples", unit="count", label="Frames in block", role=ROLE_IDENTIFIER),
            Column("n_blocks", unit="count", label="Blocks", role=ROLE_IDENTIFIER),
            Column("n_samples_used", unit="count", label="Frames used", role=ROLE_IDENTIFIER),
            Column("confidence_level", unit="fraction", label="Confidence level", role=ROLE_IDENTIFIER),
            Column("block_mean", unit="fraction", label="Occupancy (block mean)", role=ROLE_METRIC),
            Column("mean", unit="fraction", label="Occupancy (mean of blocks)", role=ROLE_METRIC),
            Column("sd_block_means", unit="fraction", label="SD of block means", role=ROLE_METRIC),
            Column("sem_block_means", unit="fraction", label="SEM of block means", role=ROLE_METRIC),
            Column("ci_low", unit="fraction", label="CI low", role=ROLE_METRIC),
            Column("ci_high", unit="fraction", label="CI high", role=ROLE_METRIC),
        ),
    ),
    LigandRotatableBondDihedralDiagramsCSVFile: AnalysisSchema(
        # One row per rotatable bond, carrying its 2D depiction as inline SVG.
        # Nothing per-frame, so nothing collectable -- it exists to give the
        # torsion panels their diagram.
        row_scope=ROW_SCOPE_REDUCTION,
        columns=(
            Column("bond_index", unit="", label="Rotatable bond index", role=ROLE_IDENTIFIER),
            Column("bond_label", unit="", label="Bond", role=ROLE_DETAIL),
            Column("torsion_label", unit="", label="Torsion", role=ROLE_DETAIL),
            Column("svg", unit="", label="Diagram (SVG)", role=ROLE_DETAIL),
        ),
    ),
    # ------------------------------------------------------ collected outputs
    ScopeTrialSummaryCSV: AnalysisSchema(
        # No `metrics` on purpose: this file is *already collected* output. A
        # metric declaration would make ScopeTrialCollector treat its own
        # summary as a re-collectable source and fold it into itself.
        row_scope=ROW_SCOPE_FRAME,
        columns=(
            Column("env", unit="", label="Environment", role=ROLE_IDENTIFIER),
            Column("trial", unit="", label="Trial", role=ROLE_IDENTIFIER),
            Column("stage", unit="", label="Stage", role=ROLE_IDENTIFIER),
            Column("lambda", unit="", label="Lambda", role=ROLE_IDENTIFIER),
            Column("metric", unit="", label="Metric", role=ROLE_IDENTIFIER),
        )
        + _FRAME_AXIS
        + (Column("value", unit="", label="Value", role=ROLE_DETAIL),),
    ),
    ScopeTrialStatsCSV: AnalysisSchema(
        # Likewise already collected; see ScopeTrialSummaryCSV above.
        row_scope=ROW_SCOPE_REDUCTION,
        columns=(
            Column("env", unit="", label="Environment", role=ROLE_IDENTIFIER),
            Column("trial", unit="", label="Trial", role=ROLE_IDENTIFIER),
            Column("stage", unit="", label="Stage", role=ROLE_IDENTIFIER),
            Column("lambda", unit="", label="Lambda", role=ROLE_IDENTIFIER),
            Column("metric", unit="", label="Metric", role=ROLE_AXIS),
            Column("n", unit="count", label="Frames", role=ROLE_IDENTIFIER),
            Column("mean", unit="", label="Mean", role=ROLE_METRIC),
            Column("std", unit="", label="Standard deviation", role=ROLE_METRIC),
            Column("sem", unit="", label="Standard error", role=ROLE_METRIC),
            Column("ci_low", unit="", label="CI low", role=ROLE_METRIC),
            Column("ci_high", unit="", label="CI high", role=ROLE_METRIC),
            Column("trial_spread_std", unit="", label="Trial-spread SD", role=ROLE_METRIC),
            Column("trial_spread_range", unit="", label="Trial-spread range", role=ROLE_METRIC),
        ),
    ),
    # ------------------------------------------------------------ not tabular
    ContactBarcodePlotPNG: AnalysisSchema(
        row_scope=ROW_SCOPE_OPAQUE,
        dialect=DIALECT_OPAQUE,
        content_type="image/png",
    ),
    ProLIFLigNetworkHTML: AnalysisSchema(
        row_scope=ROW_SCOPE_OPAQUE,
        dialect=DIALECT_OPAQUE,
        content_type="text/html",
    ),
    AnalysisReportHTML: AnalysisSchema(
        row_scope=ROW_SCOPE_OPAQUE,
        dialect=DIALECT_OPAQUE,
        content_type="text/html",
    ),
    ScopeTrialReportHTML: AnalysisSchema(
        row_scope=ROW_SCOPE_OPAQUE,
        dialect=DIALECT_OPAQUE,
        content_type="text/html",
    ),
    # The manifest describes the *other* outputs; it is not itself tabular data
    # and must never be described as a source of metrics, or a manifest written
    # for a directory that already contains one would recurse into itself.
    ScopeAnalysisManifestJSON: AnalysisSchema(
        row_scope=ROW_SCOPE_OPAQUE,
        dialect=DIALECT_OPAQUE,
        content_type="application/json",
    ),
    # `WatpocketDrawPDB` is deliberately not `@fileartifact`-decorated (see
    # `artifacts/analysis/misc.py`), but it is still a real emitted output, so it
    # is keyed here like any other.
    WatpocketDrawPDB: AnalysisSchema(
        row_scope=ROW_SCOPE_OPAQUE,
        dialect=DIALECT_OPAQUE,
        content_type="chemical/x-pdb",
    ),
    # -- replica-exchange walker diffusion ------------------------------------------
    #
    # Every one of these is ROW_SCOPE_REDUCTION, and none carries `frame`/`time_ps`.
    # A remlog has no trajectory frames: its axis is the *exchange attempt*. Declaring
    # them frame-scoped would be a lie the contract cannot catch (rule 2 would demand a
    # frame axis they cannot supply) and would invite `ScopeTrialCollector` to densify
    # exchange-indexed counts against an MD frame axis, which means nothing.
    ScopeREMWalkerTrajectoryCSV: AnalysisSchema(
        # Columns are `walker_1 .. walker_n` for *this* run's ladder size, so there is no
        # fixed column set to declare -- the dialect carries the meaning, exactly as it
        # does for the ProLIF matrix.
        row_scope=ROW_SCOPE_REDUCTION,
        dialect=DIALECT_WIDE_MATRIX,
    ),
    ScopeREMAcceptanceMatrixCSV: AnalysisSchema(
        row_scope=ROW_SCOPE_REDUCTION,
        dialect=DIALECT_WIDE_MATRIX,
    ),
    ScopeREMDiffusionCSV: AnalysisSchema(
        row_scope=ROW_SCOPE_REDUCTION,
        metrics=(
            Metric(
                column="squared_displacement",
                name="squared_displacement",
                label="Squared displacement",
                unit="",
            ),
        ),
        columns=(
            Column("exchange", unit="", label="Exchange", role=ROLE_IDENTIFIER),
            Column("start_window", unit="", label="Starting window", role=ROLE_IDENTIFIER),
            # Windows squared: a ladder index has no physical unit, so neither does its
            # squared displacement.
            Column("squared_displacement", unit="", label="Squared displacement", role=ROLE_METRIC),
        ),
    ),
    ScopeREMOccupancyCSV: AnalysisSchema(
        row_scope=ROW_SCOPE_REDUCTION,
        metrics=(
            Metric(
                column="occupancy_fraction",
                name="occupancy",
                label="Occupancy",
                unit="fraction",
            ),
        ),
        columns=(
            Column("start_window", unit="", label="Starting window", role=ROLE_IDENTIFIER),
            Column("window", unit="", label="Window", role=ROLE_IDENTIFIER),
            Column("occupancy_fraction", unit="fraction", label="Occupancy", role=ROLE_METRIC),
        ),
    ),
    ScopeREMExchangeAcceptanceCSV: AnalysisSchema(
        row_scope=ROW_SCOPE_REDUCTION,
        metrics=(
            Metric(
                column="acceptance_fraction",
                name="acceptance",
                label="Exchange acceptance",
                unit="fraction",
            ),
        ),
        columns=(
            Column("walker", unit="", label="Walker", role=ROLE_IDENTIFIER),
            Column("window", unit="", label="Window", role=ROLE_IDENTIFIER),
            # Evidence behind the probability, not an observable in its own right: a cell
            # backed by two attempts and one backed by two thousand are not comparable,
            # and the plot greys out the under-sampled ones on this column.
            Column("attempts_count", unit="count", label="Attempts", role=ROLE_DETAIL),
            Column("acceptance_fraction", unit="fraction", label="Exchange acceptance", role=ROLE_METRIC),
        ),
    ),
    ScopeREMExchangeFluxCSV: AnalysisSchema(
        row_scope=ROW_SCOPE_REDUCTION,
        metrics=(
            Metric(column="k_up_per_attempt", name="k_up", label="Upward rate", unit="per_attempt"),
            Metric(column="k_down_per_attempt", name="k_down", label="Downward rate", unit="per_attempt"),
            Metric(
                column="gross_flux_per_attempt",
                name="gross_flux",
                label="Gross walker flux",
                unit="per_attempt",
            ),
        ),
        columns=(
            Column("window", unit="", label="Window", role=ROLE_IDENTIFIER),
            Column("residence_count", unit="count", label="Residence", role=ROLE_DETAIL),
            Column("k_up_per_attempt", unit="per_attempt", label="Upward rate", role=ROLE_METRIC),
            Column("k_down_per_attempt", unit="per_attempt", label="Downward rate", role=ROLE_METRIC),
            Column("up_crossings_count", unit="count", label="Upward crossings", role=ROLE_DETAIL),
            Column("down_crossings_count", unit="count", label="Downward crossings", role=ROLE_DETAIL),
            # Identically zero across every boundary, because the walkers are a permutation
            # of the windows at every step. Kept as a detail column precisely because it is
            # a consistency check rather than a result.
            Column("net_flux_per_attempt", unit="per_attempt", label="Net walker flux", role=ROLE_DETAIL),
            Column("gross_flux_per_attempt", unit="per_attempt", label="Gross walker flux", role=ROLE_METRIC),
        ),
    ),
    ScopeREMReplicaFlowCSV: AnalysisSchema(
        row_scope=ROW_SCOPE_REDUCTION,
        metrics=(
            Metric(column="f_up_fraction", name="f_up", label="Up-moving fraction", unit="fraction"),
            Metric(column="optimal_density", name="optimal_density", label="Suggested window density", unit=""),
        ),
        columns=(
            Column("window", unit="", label="Window", role=ROLE_IDENTIFIER),
            Column("f_up_fraction", unit="fraction", label="Up-moving fraction", role=ROLE_METRIC),
            Column("n_up_count", unit="count", label="Up-labeled frames", role=ROLE_DETAIL),
            Column("n_down_count", unit="count", label="Down-labeled frames", role=ROLE_DETAIL),
            Column("f_drop_fraction", unit="fraction", label="Flow drop", role=ROLE_DETAIL),
            Column("up_current_per_attempt", unit="per_attempt", label="Up current", role=ROLE_DETAIL),
            # Both are normalized to mean 1 across boundaries, so they are relative and
            # carry no unit.
            Column("diffusivity", unit="", label="Relative diffusivity", role=ROLE_DETAIL),
            Column("optimal_density", unit="", label="Suggested window density", role=ROLE_METRIC),
        ),
    ),
    ScopeREMRoundTripCSV: AnalysisSchema(
        row_scope=ROW_SCOPE_REDUCTION,
        metrics=(Metric(column="round_trips_count", name="round_trips", label="Round trips", unit="count"),),
        columns=(
            Column("window", unit="", label="Starting window", role=ROLE_IDENTIFIER),
            Column("traversals_count", unit="count", label="End-to-end traversals", role=ROLE_DETAIL),
            Column("round_trips_count", unit="count", label="Round trips", role=ROLE_METRIC),
        ),
    ),
    ScopeREMTraversalTimeCSV: AnalysisSchema(
        row_scope=ROW_SCOPE_REDUCTION,
        metrics=(
            Metric(
                column="traversal_time_attempt",
                name="traversal_time",
                label="Traversal time",
                unit="attempt",
            ),
        ),
        columns=(
            Column("traversal_index", unit="", label="Traversal", role=ROLE_IDENTIFIER),
            Column("traversal_time_attempt", unit="attempt", label="Traversal time", role=ROLE_METRIC),
        ),
    ),
    ScopeREMConvergenceCSV: AnalysisSchema(
        row_scope=ROW_SCOPE_REDUCTION,
        metrics=(Metric(column="f_up_fraction", name="f_up", label="Up-moving fraction", unit="fraction"),),
        columns=(
            Column("block_index", unit="", label="Block", role=ROLE_IDENTIFIER),
            Column("window", unit="", label="Window", role=ROLE_IDENTIFIER),
            Column("f_up_fraction", unit="fraction", label="Up-moving fraction", role=ROLE_METRIC),
            Column("traversals_count", unit="count", label="End-to-end traversals", role=ROLE_DETAIL),
            Column("round_trips_count", unit="count", label="Round trips", role=ROLE_DETAIL),
        ),
    ),
    ScopeREMWalkerDriftCSV: AnalysisSchema(
        row_scope=ROW_SCOPE_REDUCTION,
        metrics=(Metric(column="drift_per_attempt", name="drift", label="Net drift", unit="per_attempt"),),
        columns=(
            Column("walker", unit="", label="Walker", role=ROLE_IDENTIFIER),
            Column("window", unit="", label="Window", role=ROLE_IDENTIFIER),
            Column("k_up_per_attempt", unit="per_attempt", label="Upward rate", role=ROLE_DETAIL),
            Column("k_down_per_attempt", unit="per_attempt", label="Downward rate", role=ROLE_DETAIL),
            Column("drift_per_attempt", unit="per_attempt", label="Net drift", role=ROLE_METRIC),
            Column("residence_count", unit="count", label="Residence", role=ROLE_DETAIL),
        ),
    ),
    ScopeREMSummaryJSON: AnalysisSchema(
        row_scope=ROW_SCOPE_OPAQUE,
        dialect=DIALECT_OPAQUE,
        content_type="application/json",
    ),
    ScopeREMReportHTML: AnalysisSchema(
        row_scope=ROW_SCOPE_OPAQUE,
        dialect=DIALECT_OPAQUE,
        content_type="text/html",
    ),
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

    Notes
    -----
    Resolution is by ``issubclass`` over :data:`SCHEMAS` in insertion order, so
    a subclass declared *before* its base wins.  Keep the most specific entries
    first when adding related classes.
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


def analysis_label_for(path: Union[str, Path], prefix: str) -> str:
    """Return the per-instance analysis label encoded in a filename, or ``""``.

    The producing worknode writes ``{prefix}[@{label}]{suffix}``; this is the
    inverse.  It reads from a bare :class:`~pathlib.Path` rather than from an
    artifact instance because :func:`~amberscope.analysis.load.discover` only ever
    has the path -- and having the collector and the loader derive the label two
    different ways is exactly the divergence ``read_series`` exists to prevent.

    A ``_``-delimited remainder is **not** a label: the filename grammar already
    spends ``_`` on the sysname and discriminator slots, so ``ligand-rmsd_sys.dat``
    must keep reporting the bare ``ligand-rmsd``.

    Parameters
    ----------
    path : str or Path
        The output file.
    prefix : str
        The artifact class's filename prefix.

    Returns
    -------
    str
        The label, or ``""`` when the name carries none.

    Examples
    --------
    >>> analysis_label_for(Path("ligand-rmsd@lig1.dat"), "ligand-rmsd")
    'lig1'
    >>> analysis_label_for(Path("ligand-rmsd_sys.dat"), "ligand-rmsd")
    ''
    >>> analysis_label_for(Path("ligand-rmsd.dat"), "ligand-rmsd")
    ''
    """
    stem = Path(path).stem
    if not stem.startswith(prefix):
        return ""
    remainder = stem[len(prefix) :]
    if not remainder.startswith(ANALYSIS_LABEL_SEPARATOR):
        return ""
    return remainder[len(ANALYSIS_LABEL_SEPARATOR) :].split("_")[0]


def labeled_prefix(prefix: str, label: str) -> str:
    """Return ``{prefix}[@{label}]`` -- the metric-name counterpart of the filename.

    Examples
    --------
    >>> labeled_prefix("ligand-rmsd", "lig1")
    'ligand-rmsd@lig1'
    >>> labeled_prefix("ligand-rmsd", "")
    'ligand-rmsd'
    """
    return f"{prefix}{ANALYSIS_LABEL_SEPARATOR}{label}" if label else prefix


def split_labeled_metric(name: str) -> tuple[str, str]:
    """Split a metric name into its unlabeled form and its analysis label.

    The inverse of :func:`labeled_prefix` applied inside :func:`metric_name`.
    Consumers that look a metric up by declared name -- the report's
    ``_METRIC_TITLES``, say -- need the base; consumers that draw it need the
    label.  Both come from here so the grammar has exactly one parser.

    Examples
    --------
    >>> split_labeled_metric("ligand-rmsd@lig1")
    ('ligand-rmsd', 'lig1')
    >>> split_labeled_metric("protein-ligand-hbonds@lig1:count")
    ('protein-ligand-hbonds:count', 'lig1')
    >>> split_labeled_metric("ligand-rmsd")
    ('ligand-rmsd', '')
    """
    if ANALYSIS_LABEL_SEPARATOR not in name:
        return name, ""
    prefix, _, remainder = name.partition(ANALYSIS_LABEL_SEPARATOR)
    label, separator, metric = remainder.partition(":")
    return f"{prefix}{separator}{metric}", label


def collectable_metrics(artifact: object) -> tuple[Metric, ...]:
    """Return the metrics ``artifact`` may contribute to the trial summary.

    Returns an empty tuple both for artifacts with no declared schema and for
    artifacts whose schema declares no metrics; use :func:`schema_for` to tell
    those two cases apart.
    """
    schema = schema_for(artifact)
    return schema.metrics if schema is not None else ()


def column_for(artifact: object, name: str) -> Optional[Column]:
    """Return ``artifact``'s declared :class:`Column` called ``name``.

    Parameters
    ----------
    artifact : object
        An artifact instance or class.
    name : str
        A column name as it appears in the file's header.

    Returns
    -------
    Column or None
        ``None`` when the artifact has no schema, or its schema does not declare
        a column by that name.
    """
    schema = schema_for(artifact)
    return None if schema is None else schema.column(name)


def axis_title_for(artifact: object, column: Optional[str] = None, *, default: str = "") -> str:
    """Return the declared axis title for a column, or for the primary metric.

    Parameters
    ----------
    artifact : object
        An artifact instance or class.
    column : str, optional
        A column name.  When ``None`` (the default), the artifact's *primary*
        metric -- ``metrics[0]`` -- is used instead.
    default : str, keyword-only, default ""
        Returned when nothing is declared.

    Returns
    -------
    str
        ``"Label (unit)"``, the bare label for a dimensionless quantity, or
        ``default``.

    Examples
    --------
    >>> from amberstudio.artifacts.analysis import LigandRMSDDataFile
    >>> axis_title_for(LigandRMSDDataFile)
    'Ligand RMSD (Å)'
    >>> axis_title_for(LigandRMSDDataFile, "time_ps")
    'Time (ps)'
    >>> axis_title_for(LigandRMSDDataFile, "nope", default="fallback")
    'fallback'
    """
    if column is not None:
        declared = column_for(artifact, column)
        return default if declared is None else (declared.axis_title or default)
    schema = schema_for(artifact)
    if schema is None or not schema.metrics:
        return default
    return schema.metrics[0].axis_title


def label_for(artifact: object, *, default: str = "") -> str:
    """Return the human-readable label of ``artifact``'s primary metric.

    Parameters
    ----------
    artifact : object
        An artifact instance or class.
    default : str, keyword-only, default ""
        Returned when the artifact has no schema or no metrics.
    """
    schema = schema_for(artifact)
    if schema is None or not schema.metrics:
        return default
    return schema.metrics[0].label
