"""CSV-file artifact definitions for amberscope trajectory analysis.

These classes were migrated out of ``amberstudio.artifacts.analysis.csvfile``.
They deliberately keep their original names, ``prefix``, ``suffix`` and ``tags``
so ``ArtifactRegistry.create_instance_by_filename`` and ``artifactmap.yaml``
resolution is unchanged across the move.

They subclass ``amberstudio``'s ``BaseCSVFile`` across the package boundary,
which ``ArtifactRegistry`` permits: it only requires that the first base class
name starts with ``Base``.
"""

from amberstudio.artifacts.analysis.csvfile import BaseCSVFile
from amberstudio.artifacts.artifactsdecorators import fileartifact
from amberstudio.primitives import filepath_t

__all__ = (
    "ProLIFContactsCSVFile",
    "ContactFrequencySummaryCSVFile",
    "ContactFrequencyBlockSummaryCSVFile",
    "ProteinLigandSaltBridgeCSVFile",
    "ProteinLigandWaterBridgeCSVFile",
    "LigandRotatableBondDihedralsCSVFile",
    "LigandRotatableBondDihedralDiagramsCSVFile",
    "WatpocketCSVFile",
)


@fileartifact
class ProLIFContactsCSVFile(BaseCSVFile):
    """The wide protein-ligand interaction matrix ProLIF fingerprinting produces.

    Written by :class:`~amberscope.worknodes.analysis.prolifcontacts.ProteinLigandContacts`
    as ``prolif-contacts[_<label>]_<sysname>.csv``.  One row per frame, one column per
    (ligand group, protein residue, interaction type) triple, each cell a boolean
    "was this interaction present".  Its four-level header is the ``prolif-wide``
    dialect, which only :func:`amberscope.analysis.load.read_table` knows how to parse.

    Column-level detail is declared once, in
    :data:`amberscope.analysis.schema.SCHEMAS`, which is the single authority on
    which of its columns are observables; it is not restated here.
    """

    prefix: str = "prolif-contacts"
    suffix: str = ".csv"
    tags: tuple[str, ...] = ("contacts", "prolif")

    def __init__(self, filepath: filepath_t, *args, **kwargs) -> None:
        super().__init__(filepath, *args, prefix=self.prefix, suffix=self.suffix, **kwargs)


@fileartifact
class ContactFrequencySummaryCSVFile(BaseCSVFile):
    """Per-interaction occupancy, reduced over the whole trajectory.

    Written by
    :class:`~amberscope.worknodes.analysis.contactsummary.ContactFrequencySummary` as
    ``contact-frequency-summary[_<label>]_<sysname>.csv``.  One row per surviving
    interaction with the fraction of frames in which it was present.  It carries no
    frame axis, so it is a report/S3 artifact and never reaches ``ScopeTrialCollector``.

    Column-level detail is declared once, in
    :data:`amberscope.analysis.schema.SCHEMAS`, which is the single authority on
    which of its columns are observables; it is not restated here.
    """

    prefix: str = "contact-frequency-summary"
    suffix: str = ".csv"
    tags: tuple[str, ...] = ("contacts", "summary")

    def __init__(self, filepath: filepath_t, *args, **kwargs) -> None:
        super().__init__(filepath, *args, prefix=self.prefix, suffix=self.suffix, **kwargs)


@fileartifact
class ContactFrequencyBlockSummaryCSVFile(BaseCSVFile):
    """Contact occupancy recomputed within contiguous blocks of frames.

    Written by
    :class:`~amberscope.worknodes.analysis.contactsummary.ContactFrequencySummary` when
    ``block_average=True``, as ``contact-frequency-block-summary[_<label>]_<sysname>.csv``.
    One row per (interaction, block); it is what lets the report say whether a
    50%-occupied contact was uniformly present or present only early on.  Frame-reduced,
    so it never reaches ``ScopeTrialCollector``.

    Column-level detail is declared once, in
    :data:`amberscope.analysis.schema.SCHEMAS`, which is the single authority on
    which of its columns are observables; it is not restated here.
    """

    prefix: str = "contact-frequency-block-summary"
    suffix: str = ".csv"
    tags: tuple[str, ...] = ("contacts", "summary", "block")

    def __init__(self, filepath: filepath_t, *args, **kwargs) -> None:
        super().__init__(filepath, *args, prefix=self.prefix, suffix=self.suffix, **kwargs)


@fileartifact
class ProteinLigandSaltBridgeCSVFile(BaseCSVFile):
    """Event table of oppositely charged protein-ligand atom pairs within a cutoff.

    Written by
    :class:`~amberscope.worknodes.analysis.bridges.ProteinLigandSaltBridgeAnalysis` as
    ``protein-ligand-salt-bridges[_<label>]_<sysname>.csv``.  One row per observed
    contact, so a frame in which none occurred contributes **no row at all** -- which is
    why the collector densifies its count against the trial frame axis before averaging.

    Column-level detail is declared once, in
    :data:`amberscope.analysis.schema.SCHEMAS`, which is the single authority on
    which of its columns are observables; it is not restated here.
    """

    prefix: str = "protein-ligand-salt-bridges"
    suffix: str = ".csv"
    tags: tuple[str, ...] = ("saltbridge", "protein", "ligand")

    def __init__(self, filepath: filepath_t, *args, **kwargs) -> None:
        super().__init__(filepath, *args, prefix=self.prefix, suffix=self.suffix, **kwargs)


@fileartifact
class ProteinLigandWaterBridgeCSVFile(BaseCSVFile):
    """Event table of water oxygens bridging ligand and protein in one frame.

    Written by
    :class:`~amberscope.worknodes.analysis.bridges.ProteinLigandWaterBridgeAnalysis` as
    ``protein-ligand-water-bridges[_<label>]_<sysname>.csv``.  One row per bridging
    water per frame; frames with no bridge are absent, so its count is densified by the
    collector rather than averaged as-is.

    Column-level detail is declared once, in
    :data:`amberscope.analysis.schema.SCHEMAS`, which is the single authority on
    which of its columns are observables; it is not restated here.
    """

    prefix: str = "protein-ligand-water-bridges"
    suffix: str = ".csv"
    tags: tuple[str, ...] = ("water", "bridge", "protein", "ligand")

    def __init__(self, filepath: filepath_t, *args, **kwargs) -> None:
        super().__init__(filepath, *args, prefix=self.prefix, suffix=self.suffix, **kwargs)


@fileartifact
class LigandRotatableBondDihedralsCSVFile(BaseCSVFile):
    """Per-frame torsion angles for every detected ligand rotatable bond.

    Written by
    :class:`~amberscope.worknodes.analysis.dihedrals.LigandRotatableBondDihedrals` as
    ``ligand-rotatable-bond-dihedrals[_<label>]_<sysname>.csv``.  Angles are wrapped to
    ``[-180, 180)``.  They are magnitudes rather than counts, so the collector
    deliberately extracts nothing from this table -- it is declared in ``_CSV_TYPES``
    only so that zero contribution is logged rather than looking like an oversight.

    Column-level detail is declared once, in
    :data:`amberscope.analysis.schema.SCHEMAS`, which is the single authority on
    which of its columns are observables; it is not restated here.
    """

    prefix: str = "ligand-rotatable-bond-dihedrals"
    suffix: str = ".csv"
    tags: tuple[str, ...] = ("ligand", "dihedral", "torsion")

    def __init__(self, filepath: filepath_t, *args, **kwargs) -> None:
        super().__init__(filepath, *args, prefix=self.prefix, suffix=self.suffix, **kwargs)


@fileartifact
class LigandRotatableBondDihedralDiagramsCSVFile(BaseCSVFile):
    """One labeled 2D SVG depiction per detected ligand torsion.

    Written by
    :class:`~amberscope.worknodes.analysis.dihedrals.LigandRotatableBondDihedrals` as
    ``ligand-rotatable-bond-dihedral-diagrams[_<label>]_<sysname>.csv``: a CSV whose
    cells hold RDKit-rendered SVG markup, embedded directly into the HTML report so a
    reader can see *which* bond each angle distribution belongs to.  Not a numeric
    table and not an observable source.

    Column-level detail is declared once, in
    :data:`amberscope.analysis.schema.SCHEMAS`, which is the single authority on
    which of its columns are observables; it is not restated here.
    """

    prefix: str = "ligand-rotatable-bond-dihedral-diagrams"
    suffix: str = ".csv"
    tags: tuple[str, ...] = ("ligand", "dihedral", "diagram")

    def __init__(self, filepath: filepath_t, *args, **kwargs) -> None:
        super().__init__(filepath, *args, prefix=self.prefix, suffix=self.suffix, **kwargs)


@fileartifact
class WatpocketCSVFile(BaseCSVFile):
    """Per-frame water occupancy of a defined pocket.

    Written by :class:`~amberscope.worknodes.watpocket.Watpocket` as
    ``watpocket_<sysname>.csv``, with the header pinned by
    :data:`amberscope.worknodes.watpocket.WATPOCKET_CSV_HEADER`.  It is frame-dense --
    every frame gets a row, including frames with zero waters -- which is what makes it
    usable both as a trial metric and as a frame-axis source for the collector's
    two-pass densification.

    Column-level detail is declared once, in
    :data:`amberscope.analysis.schema.SCHEMAS`, which is the single authority on
    which of its columns are observables; it is not restated here.
    """

    prefix: str = "watpocket"
    suffix: str = ".csv"
    tags: tuple[str, ...] = tuple()

    def __init__(self, filepath: filepath_t, *args, **kwargs) -> None:
        super().__init__(filepath, *args, prefix=self.prefix, suffix=self.suffix, **kwargs)
