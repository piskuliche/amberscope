"""Remove a staged run group from local disk once its analysis is published.

Why this exists
---------------

:func:`~amberscope.rerun.fetch.run_download_plan` writes a verbatim copy of part of
the source backup under ``<out>/<group>[/<partition>]/__trials__/``, and nothing used
to delete it.  A whole-campaign sweep is ~90 GB of endpoint trajectories
(``amberscope_plans/scopererun-campaign-sweep-26-08-14.md``), so a 72-unit run needs a
teardown per unit, not merely the pre-flight ``--max-total-bytes`` budget: that budget
refuses to *start* an oversized sweep, and frees nothing once one is running.

Everything here is pure filesystem.  Deciding *whether* a unit may be reaped needs the
S3 destination listed, and that lives on
:class:`~amberscope.rerun.runner.S3BackupAnalysisRunner` where the client already is.

Two properties are load-bearing
-------------------------------

**Links are deleted, never followed.**  The staged tree is full of relative symlinks
into ``__trials__`` -- ``__seed__`` (``stage.py:520``), every
``ScopeRerunSource.work_dir`` (``rerunsource.py:266-267``) and every
``ScopeStateSlice`` output (``stateslice.py:282-283``).  ``shutil.rmtree`` unlinks a
symlink rather than recursing through it, and :func:`tree_bytes` stats with
``follow_symlinks=False``, so a trajectory is counted exactly once -- in
``__trials__``, where the bytes actually are -- and can never be reached twice.

**The root the caller named is never removed.**  :func:`prune_empty_parents` walks up
from a reaped directory removing empty parents, and stops *at* its ``stop`` argument
without touching it.  A partitioned CBFE group puts three units under one
``<out>/<group>/``, so that intermediate directory has to go once the last partition
is reaped -- but ``<out>`` itself belongs to whoever passed ``--out``.
"""

from __future__ import annotations

import logging
import os
import shutil
from pathlib import Path
from typing import Optional

__all__ = (
    "prune_empty_parents",
    "reap_tree",
    "tree_bytes",
)

logger = logging.getLogger(__name__)


def tree_bytes(path: Path) -> int:
    """Return the total size of the regular files under ``path``.

    Symlinks are stat'ed with ``follow_symlinks=False`` and directory recursion does
    not follow them either, so the staged tree's many links into ``__trials__``
    contribute their own trivial size and never their target's.  A trajectory is
    therefore counted once, which is what makes the reported figure equal to the disk
    space the reap actually frees.

    Parameters
    ----------
    path : Path
        A directory, a file, or something that does not exist.

    Returns
    -------
    int
        ``0`` for a missing path, so a caller can report a no-op reap without a
        separate existence check.
    """
    path = Path(path)
    if not path.exists() and not path.is_symlink():
        return 0
    if not path.is_dir() or path.is_symlink():
        return _size_of(path)

    total = 0
    for dirpath, _, filenames in os.walk(path, followlinks=False):
        for filename in filenames:
            total += _size_of(Path(dirpath, filename))
    return total


def _size_of(path: Path) -> int:
    """Return one path's own size, or ``0`` when it cannot be stat'ed.

    A dangling symlink is expected here rather than exceptional: reaping
    ``__trials__`` before the rest of a unit's tree leaves exactly that behind.
    """
    try:
        return path.stat(follow_symlinks=False).st_size
    except OSError:
        return 0


def reap_tree(path: Path, *, node_logger: Optional[logging.Logger] = None) -> int:
    """Delete ``path`` and everything under it, returning the bytes freed.

    Parameters
    ----------
    path : Path
        The directory to remove.  A missing path is a no-op, so this is safe to call
        on a unit that was never staged.
    node_logger : logging.Logger, optional
        Defaults to this module's logger.

    Returns
    -------
    int
        What :func:`tree_bytes` measured before the removal.  ``0`` when there was
        nothing to remove.

    Raises
    ------
    OSError
        Whatever ``shutil.rmtree`` raises.  Not swallowed: a reap that silently
        failed would leave the disk filling up while the log said it had been freed,
        and the caller decides whether that is fatal for its unit.
    """
    active_logger = node_logger if node_logger is not None else logger
    path = Path(path)
    if not path.exists() and not path.is_symlink():
        active_logger.debug("Nothing to reap at %s.", path)
        return 0

    freed = tree_bytes(path)
    shutil.rmtree(path)
    active_logger.debug("Reaped %s (%d byte(s)).", path, freed)
    return freed


def prune_empty_parents(start: Path, *, stop: Path, node_logger: Optional[logging.Logger] = None) -> int:
    """Remove empty ancestor directories of ``start``, halting at ``stop``.

    Walks ``start`` itself and then upwards, ``rmdir``-ing each directory that is
    empty.  Stops at the first non-empty directory, at ``stop``, or as soon as the
    walk leaves ``stop``'s subtree -- whichever comes first.  ``stop`` is never
    removed even when it is empty.

    Parameters
    ----------
    start : Path
        Where to start.  Usually the reaped unit's parent, i.e. ``<out>/<group>/``
        for a partitioned run.
    stop : Path
        The boundary, exclusive.  Usually ``S3BackupAnalysisRunner.output_root``.
    node_logger : logging.Logger, optional

    Returns
    -------
    int
        How many directories were removed.

    Examples
    --------
    >>> import tempfile
    >>> from pathlib import Path
    >>> root = Path(tempfile.mkdtemp())
    >>> Path(root, "group", "partition").mkdir(parents=True)
    >>> prune_empty_parents(Path(root, "group", "partition"), stop=root)
    2
    >>> root.is_dir()
    True
    """
    active_logger = node_logger if node_logger is not None else logger
    stop = Path(stop).resolve()
    current = Path(start).resolve()
    removed = 0

    while current != stop and stop in current.parents:
        if not current.is_dir() or current.is_symlink():
            break
        if any(current.iterdir()):
            break
        current.rmdir()
        active_logger.debug("Pruned empty directory %s.", current)
        removed += 1
        current = current.parent
    return removed
