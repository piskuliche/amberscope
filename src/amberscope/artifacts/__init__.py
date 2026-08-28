"""Every amberscope artifact class, re-exported as one flat namespace.

Star-imports :mod:`amberscope.artifacts.analysis` and re-exports its ``__all__``
unchanged, so ``from amberscope.artifacts import ProLIFContactsCSVFile`` works without
knowing which submodule defines it.  ``__all__`` is taken from the submodule rather than
restated, so it cannot drift.

**Importing this package has a side effect**: ``@fileartifact`` registers each decorated
class with ``ArtifactRegistry`` at import time, which is what makes
``create_instance_by_filename`` and ``artifactmap.yaml`` resolution work.  Both the
class-name and the ``(prefix, suffix, tags)`` namespaces are global and flat across
amberstudio + amberscope + ideayacustom; a collision is an import-time crash, not a
warning.  This is why ``amberscope/__init__.py`` imports artifacts *first*: work node
declarations reference artifact classes.

See the **Dev Guide**'s ``artifacts`` page for the per-class reference, and
:data:`amberscope.analysis.schema.SCHEMAS` for which of their columns are observables.
"""

from .analysis import *  # noqa: F401,F403
from .analysis import __all__ as _analysis_all

__all__ = tuple(_analysis_all)
