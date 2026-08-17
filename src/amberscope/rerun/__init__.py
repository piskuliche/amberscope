"""Re-analysis of an ``s3_backup_url`` backup tree.

``amberstudio``'s :class:`~amberstudio.worknodes.s3backup.S3Backup` funnel is
*write-only*: production flows push per-trial trajectories, restarts, mdouts and
remlogs to S3 and nothing can point back at an ``s3://…`` prefix and re-run the
analysis afterwards.  This subpackage is the read side.

The modules are layered, bottom up:

``keys``
    Pure functions over the S3 key grammar ``S3Backup`` writes.  Everything else
    depends on it, and nothing in it touches the network or the filesystem.
``index``
    Turns a flat object listing into a :class:`~amberscope.rerun.index.BackupIndex`
    of run groups and their per-trial node directories, with selection filters.
``fetch``
    Turns a selection into an explicit :class:`~amberscope.rerun.fetch.DownloadPlan`,
    executes it, and verifies the post-condition.  ``S3Mover``'s ``include``/``exclude``
    are ``re.search`` regexes that **fail open**, so a bare prefix download can
    silently return more or less than intended -- hence plan-then-verify.
``stage``
    Materializes the fetched payload as a ``Pipeline``-shaped tree: one system
    directory carrying an explicit ``artifactmap.yaml``, plus a ``__trials__``
    sidecar that ``Pipeline.scan_system_dirs`` deliberately never sees.
``reap``
    Takes that tree back off local disk once the analysis is published.  A
    whole-campaign sweep stages ~90 GB, so the teardown is part of the design rather
    than a convenience: ``--max-total-bytes`` refuses to *start* an oversized sweep
    but frees nothing once one is running.

This package is **not** imported by ``amberscope/__init__.py``.  That barrel
documents a strict ``artifacts -> worknodes -> flows -> injection`` import order
for registry side effects; ``rerun`` registers nothing.
"""

from __future__ import annotations

__all__ = ()
