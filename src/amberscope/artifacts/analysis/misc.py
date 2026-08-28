"""Miscellaneous artifact definitions for amberscope trajectory analysis.

Migrated out of ``amberstudio.artifacts.analysis.misc``. Names, prefixes,
suffixes, and tags are unchanged on purpose so filename-driven artifact
resolution keeps working across the move.
"""

from amberstudio.artifacts.analysis.misc import BasePNGFile
from amberstudio.artifacts.artifactsdecorators import fileartifact
from amberstudio.artifacts.baseartifact import BaseArtifactFile
from amberstudio.primitives import filepath_t

__all__ = (
    "ProLIFLigNetworkHTML",
    "AnalysisReportHTML",
    "ContactBarcodePlotPNG",
    "WatpocketDrawPDB",
)


@fileartifact
class ProLIFLigNetworkHTML(BaseArtifactFile):
    """ProLIF's interactive LigNetwork diagram of the binding-site interactions.

    Written by
    :class:`~amberscope.worknodes.analysis.prolifcontacts.ProteinLigandContacts` as
    ``prolif-lignetwork[_<label>]_<sysname>.html`` when ``write_lignetwork_html=True``.
    A self-contained interactive graph of ligand atoms, protein residues and the
    interactions between them, embedded into the analysis report in an iframe.  Opaque
    to the readers: it is a rendering, not a table.

    Column-level detail is declared once, in
    :data:`amberscope.analysis.schema.SCHEMAS`, which is the single authority on
    which of its columns are observables; it is not restated here.
    """

    prefix: str = "prolif-lignetwork"
    suffix: str = ".html"
    tags: tuple[str, ...] = ("contacts", "prolif", "html")

    def __init__(self, filepath: filepath_t, *args, **kwargs) -> None:
        super().__init__(filepath, *args, prefix=self.prefix, suffix=self.suffix, **kwargs)


@fileartifact
class AnalysisReportHTML(BaseArtifactFile):
    """The per-``(target, window, ligand)`` analysis dashboard.

    Written by :class:`~amberscope.worknodes.analysis.report.AnalysisHTMLReport` as
    ``analysis-report[_<label>]_<sysname>.html``.  One self-contained plotly page of
    roughly eleven cards -- RMSD overlay, block convergence, binding-site RMSF,
    interaction counts, contact occupancy and stability, the contact barcode, H-bond
    geometry, pocket hydration, the LigNetwork, and one panel per torsion.

    **It contains no tables.**  Per-event detail belongs in the raw CSVs beside it,
    which ``ScopeS3AnalysisBackup`` uploads alongside this file; a truncated event table
    answers no question a plot does not answer better.  Enforced by
    ``tests/worknodes/test_contact_analysis.py::test_analysis_html_report_writes_self_contained_html``.

    Column-level detail is declared once, in
    :data:`amberscope.analysis.schema.SCHEMAS`, which is the single authority on
    which of its columns are observables; it is not restated here.
    """

    prefix: str = "analysis-report"
    suffix: str = ".html"
    tags: tuple[str, ...] = ("analysis", "html", "report")

    def __init__(self, filepath: filepath_t, *args, **kwargs) -> None:
        super().__init__(filepath, *args, prefix=self.prefix, suffix=self.suffix, **kwargs)


@fileartifact
class ContactBarcodePlotPNG(BasePNGFile):
    """The contact barcode: interactions down the page, frames across it.

    Written by
    :class:`~amberscope.worknodes.analysis.contactsummary.ContactBarcodePlot` as
    ``contact-barcode[_<label>]_<sysname>.png``, one mark per frame in which an
    interaction was present.  It shows the *shape* of an occupancy over time, which the
    scalar occupancy in ``ContactFrequencySummaryCSVFile`` cannot.  Embedded into the
    analysis report as a data URI.  A PNG has no frame axis a collector could read, so
    like every derived output it reaches the report and S3 but not
    ``ScopeTrialCollector``.

    Column-level detail is declared once, in
    :data:`amberscope.analysis.schema.SCHEMAS`, which is the single authority on
    which of its columns are observables; it is not restated here.
    """

    prefix: str = "contact-barcode"
    suffix: str = ".png"
    tags: tuple[str, ...] = ("contacts", "plot")

    def __init__(self, filepath: filepath_t, *args, **kwargs) -> None:
        super().__init__(filepath, *args, prefix=self.prefix, suffix=self.suffix, **kwargs)


class WatpocketDrawPDB(BaseArtifactFile):
    """A class for watpocket draw PDB artifacts.

    Deliberately *not* decorated with ``@fileartifact``, exactly as it was in
    ``amberstudio.artifacts.analysis.misc``: its ``(prefix, suffix)`` pair is
    resolved explicitly by :class:`~amberscope.worknodes.watpocket.Watpocket`,
    not by filename lookup.
    """

    prefix: str = "watpocket"
    suffix: str = ".pdb"
    tags: tuple[str, ...] = tuple()

    def __init__(self, filepath: filepath_t, *args, **kwargs) -> None:
        super().__init__(filepath, *args, prefix=self.prefix, suffix=self.suffix, **kwargs)
