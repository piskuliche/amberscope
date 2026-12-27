"""The five migrated trajectory-analysis work nodes, plus the HTML report.

Contents: :class:`~amberscope.worknodes.analysis.prolifcontacts.ProteinLigandContacts`
and its two derived consumers
(:class:`~amberscope.worknodes.analysis.contactsummary.ContactFrequencySummary`,
:class:`~amberscope.worknodes.analysis.contactsummary.ContactBarcodePlot`), the two
bridge analyses in :mod:`~amberscope.worknodes.analysis.bridges`,
:class:`~amberscope.worknodes.analysis.dihedrals.LigandRotatableBondDihedrals`, and the
per-``(target, window, ligand)`` dashboard
:class:`~amberscope.worknodes.analysis.report.AnalysisHTMLReport`.

All of these were migrated whole-file out of ``amberstudio.worknodes.analysis`` so
amberstudio does not carry ``prolif``/``plotly``/``matplotlib`` weight.  Their class
names are unchanged, deliberately: the ``Scope*`` naming rule applies to newly authored
classes only, and renaming a migrated one would change the ``(prefix, suffix, tags)``
identity that filename-driven artifact resolution depends on.

**Importing this package has a side effect**: ``WorkNodeRegistryMeta`` registers every
class at import time.  That registration is the whole integration mechanism -- there is
no entry point and no plugin system.

Every selection string here is an **MDAnalysis** selection, not an Amber mask.

See the **Dev Guide**'s ``worknodes`` page for the narrative, and ``injection`` in the
**User Guide** for how these get wired into a production flow.
"""

from .prolifcontacts import *  # noqa: F401,F403
from .contactsummary import *  # noqa: F401,F403
from .bridges import *  # noqa: F401,F403
from .dihedrals import *  # noqa: F401,F403
from .poses import *  # noqa: F401,F403
from .report import *  # noqa: F401,F403

__all__ = (
    "ProteinLigandContacts",
    "ContactFrequencySummary",
    "ContactBarcodePlot",
    "ProteinLigandSaltBridgeAnalysis",
    "ProteinLigandWaterBridgeAnalysis",
    "LigandRotatableBondDihedrals",
    "ScopeLigandPoseRMSD",
    "AnalysisHTMLReport",
)
