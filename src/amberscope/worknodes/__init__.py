"""Every amberscope work node, re-exported as one flat namespace.

Contents: the migrated trajectory analyses and their HTML report
(:mod:`~amberscope.worknodes.analysis`), the eleven replica-exchange diagnostics
(:mod:`~amberscope.worknodes.rem`), the alchemical-window adapter
:class:`~amberscope.worknodes.stateslice.ScopeStateSlice`, the per-trial funnel and
batch reporter (:mod:`~amberscope.worknodes.trialcollect`,
:mod:`~amberscope.worknodes.trialreport`), the analysis-only S3 uploader
(:mod:`~amberscope.worknodes.s3analysis`), the results-archive payload
:class:`~amberscope.worknodes.resultsh5payload.ScopeResultsH5Payload`, the rerun entry point
:class:`~amberscope.worknodes.rerunsource.ScopeRerunSource`, and
:class:`~amberscope.worknodes.watpocket.Watpocket`.

**Importing this package has a side effect**: ``WorkNodeRegistryMeta`` registers
every class below at import time, and the class-name namespace is global and flat
across amberstudio + amberscope + ideayacustom.  That registration -- not an entry
point or a plugin system -- is what makes these nodes visible to amberstudio.

``__all__`` is the mechanical union of the submodules' own ``__all__`` tuples, in
import order.  It is built that way rather than restated by hand so a new public
name in a submodule cannot silently go missing from the barrel (and from the
``automodapi`` page generated off it).

See the **Dev Guide**'s ``worknodes`` page for the narrative version, and
``artifacts`` for what these nodes emit.
"""

from .analysis import *  # noqa: F401,F403
from .analysis import __all__ as _analysis_all
from .rem import *  # noqa: F401,F403
from .rem import __all__ as _rem_all
from .rerunsource import *  # noqa: F401,F403
from .rerunsource import __all__ as _rerunsource_all
from .resultsh5payload import *  # noqa: F401,F403
from .resultsh5payload import __all__ as _resultsh5payload_all
from .s3analysis import *  # noqa: F401,F403
from .s3analysis import __all__ as _s3analysis_all
from .stateslice import *  # noqa: F401,F403
from .stateslice import __all__ as _stateslice_all
from .trialcollect import *  # noqa: F401,F403
from .trialcollect import __all__ as _trialcollect_all
from .trialreport import *  # noqa: F401,F403
from .trialreport import __all__ as _trialreport_all
from .watpocket import *  # noqa: F401,F403
from .watpocket import __all__ as _watpocket_all

__all__ = (
    tuple(_analysis_all)
    + tuple(_rem_all)
    + tuple(_rerunsource_all)
    + tuple(_resultsh5payload_all)
    + tuple(_s3analysis_all)
    + tuple(_stateslice_all)
    + tuple(_trialcollect_all)
    + tuple(_trialreport_all)
    + tuple(_watpocket_all)
)
