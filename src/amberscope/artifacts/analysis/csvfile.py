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
    """A class for ProLIF protein-ligand contact CSV artifacts."""

    prefix: str = "prolif-contacts"
    suffix: str = ".csv"
    tags: tuple[str, ...] = ("contacts", "prolif")

    def __init__(self, filepath: filepath_t, *args, **kwargs) -> None:
        super().__init__(filepath, *args, prefix=self.prefix, suffix=self.suffix, **kwargs)


@fileartifact
class ContactFrequencySummaryCSVFile(BaseCSVFile):
    """A class for summarized protein-ligand contact frequency CSV artifacts."""

    prefix: str = "contact-frequency-summary"
    suffix: str = ".csv"
    tags: tuple[str, ...] = ("contacts", "summary")

    def __init__(self, filepath: filepath_t, *args, **kwargs) -> None:
        super().__init__(filepath, *args, prefix=self.prefix, suffix=self.suffix, **kwargs)


@fileartifact
class ContactFrequencyBlockSummaryCSVFile(BaseCSVFile):
    """A class for block-averaged contact-frequency CSV artifacts."""

    prefix: str = "contact-frequency-block-summary"
    suffix: str = ".csv"
    tags: tuple[str, ...] = ("contacts", "summary", "block")

    def __init__(self, filepath: filepath_t, *args, **kwargs) -> None:
        super().__init__(filepath, *args, prefix=self.prefix, suffix=self.suffix, **kwargs)


@fileartifact
class ProteinLigandSaltBridgeCSVFile(BaseCSVFile):
    """A class for protein-ligand salt-bridge CSV artifacts."""

    prefix: str = "protein-ligand-salt-bridges"
    suffix: str = ".csv"
    tags: tuple[str, ...] = ("saltbridge", "protein", "ligand")

    def __init__(self, filepath: filepath_t, *args, **kwargs) -> None:
        super().__init__(filepath, *args, prefix=self.prefix, suffix=self.suffix, **kwargs)


@fileartifact
class ProteinLigandWaterBridgeCSVFile(BaseCSVFile):
    """A class for protein-ligand water-bridge CSV artifacts."""

    prefix: str = "protein-ligand-water-bridges"
    suffix: str = ".csv"
    tags: tuple[str, ...] = ("water", "bridge", "protein", "ligand")

    def __init__(self, filepath: filepath_t, *args, **kwargs) -> None:
        super().__init__(filepath, *args, prefix=self.prefix, suffix=self.suffix, **kwargs)


@fileartifact
class LigandRotatableBondDihedralsCSVFile(BaseCSVFile):
    """A class for ligand rotatable-bond dihedral CSV artifacts."""

    prefix: str = "ligand-rotatable-bond-dihedrals"
    suffix: str = ".csv"
    tags: tuple[str, ...] = ("ligand", "dihedral", "torsion")

    def __init__(self, filepath: filepath_t, *args, **kwargs) -> None:
        super().__init__(filepath, *args, prefix=self.prefix, suffix=self.suffix, **kwargs)


@fileartifact
class LigandRotatableBondDihedralDiagramsCSVFile(BaseCSVFile):
    """A class for ligand rotatable-bond 2D diagram CSV artifacts."""

    prefix: str = "ligand-rotatable-bond-dihedral-diagrams"
    suffix: str = ".csv"
    tags: tuple[str, ...] = ("ligand", "dihedral", "diagram")

    def __init__(self, filepath: filepath_t, *args, **kwargs) -> None:
        super().__init__(filepath, *args, prefix=self.prefix, suffix=self.suffix, **kwargs)


@fileartifact
class WatpocketCSVFile(BaseCSVFile):
    """A class for watpocket CSV output artifacts."""

    prefix: str = "watpocket"
    suffix: str = ".csv"
    tags: tuple[str, ...] = tuple()

    def __init__(self, filepath: filepath_t, *args, **kwargs) -> None:
        super().__init__(filepath, *args, prefix=self.prefix, suffix=self.suffix, **kwargs)
