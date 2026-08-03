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
    """A class for ProLIF ligand-network HTML artifacts."""

    prefix: str = "prolif-lignetwork"
    suffix: str = ".html"
    tags: tuple[str, ...] = ("contacts", "prolif", "html")

    def __init__(self, filepath: filepath_t, *args, **kwargs) -> None:
        super().__init__(filepath, *args, prefix=self.prefix, suffix=self.suffix, **kwargs)


@fileartifact
class AnalysisReportHTML(BaseArtifactFile):
    """A class for analysis dashboard HTML artifacts."""

    prefix: str = "analysis-report"
    suffix: str = ".html"
    tags: tuple[str, ...] = ("analysis", "html", "report")

    def __init__(self, filepath: filepath_t, *args, **kwargs) -> None:
        super().__init__(filepath, *args, prefix=self.prefix, suffix=self.suffix, **kwargs)


@fileartifact
class ContactBarcodePlotPNG(BasePNGFile):
    """A class for protein-ligand contact barcode plot PNG artifacts."""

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
