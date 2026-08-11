"""amberscope console entry points.

This package is deliberately **not** imported by ``amberscope/__init__.py``: that
barrel documents a strict ``artifacts -> worknodes -> flows -> injection`` import
order for registry side effects, and a CLI registers nothing.  Importing it eagerly
would also pull ``argparse`` and the whole rerun stack into every library import.
"""

from __future__ import annotations

__all__ = ()
