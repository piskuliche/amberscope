"""Upload amberscope analysis outputs to S3, never trajectories.

``ScopeS3AnalysisBackup`` subclasses amberstudio's
:class:`~amberstudio.worknodes.s3backup.BaseS3Backup` rather than forking it: the base
class already implements per-worknode staging, zstd compression, S3 key naming,
creation-script capture, and the ``__getstate__``/``__setstate__`` dance that nulls
the unpicklable boto3 client.

It subclasses ``BaseS3Backup``, **not** the concrete ``S3Backup``: ``WorkNodeRegistryMeta``
rejects inheriting from a concrete WorkNode ("Concrete WorkNodes are leaves"), and
``BaseS3Backup`` is the extension point amberstudio exposes for exactly this.  Because that
base is undecorated -- ``@worknodehelper`` captures ``run``/``_run`` off the class it
decorates -- every concrete class here applies the decorator itself, via :func:`_worknode`.

The same rule forces a second level of the same shape in this module:

* :class:`BaseScopeS3AnalysisBackup` -- undecorated, holds the implementation.
* :class:`ScopeS3AnalysisBackup` -- the leaf a live run uses.  Unchanged name and behaviour.
* :class:`ScopeRerunS3AnalysisBackup` -- the leaf a re-analysis uses, which pins the
  backup **date** so its S3 keys land in the source run's group.

``@_worknode`` is applied to each leaf and is never inherited.

The class name is deliberately **new**.  ``WorkNodeRegistryMeta`` raises on a
duplicate class name, so re-declaring ``S3Backup`` here would crash at import for
anyone with both packages installed.  ``Scope*`` is amberscope's prefix rule for
newly authored classes (``amberscope_codebase-docs/development.md`` section 1).

Two independent guards keep trajectories out of the upload, and **both** are
required:

1. A default ``artifact_types`` allow-list (:data:`DEFAULT_ANALYSIS_ARTIFACT_TYPES`)
   restricted to amberscope's analysis artifacts plus amberstudio's RMSD/RMSF/HBond
   CSV and ``.dat`` outputs.  Declarative, and the same pattern amberstudio's own
   results uploader uses.
2. A hard ``exclude_suffixes`` guard, default ``(".nc", ".dcd", ".rst7", ".parm7")``.
   The allow-list alone is **not** sufficient: ``BaseS3Backup._extract_paths`` walks
   ``filepath``, ``parent_filepath``, ``states`` and ``filepaths`` recursively, so a
   ``.nc`` nested inside a ``states`` dict on an otherwise-analysis artifact would
   otherwise be picked up and uploaded.

Note that ``binary_suffixes`` is *not* an exclusion mechanism -- it only chooses
between a raw copy and a ``.tar.zst`` archive.

``boto3`` is optional (the ``aws`` extra), so ``BaseS3Backup`` is imported under
``try/except ImportError`` following amberstudio's own pattern.  When the import
fails the class still exists (built on a stub base) but constructing it raises an
``ImportError`` naming the extra to install; :func:`build_s3_analysis_node`
centralizes that guard for every caller.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Optional, Sequence, Type

from amberstudio.artifacts import BaseArtifact
from amberstudio.artifacts.analysis import (
    BindingSiteRMSDBlockSummaryCSVFile,
    BindingSiteRMSDDataFile,
    BindingSiteRMSFBlockSummaryCSVFile,
    BindingSiteRMSFCSVFile,
    LigandRMSDBlockSummaryCSVFile,
    LigandRMSDDataFile,
    ProteinLigandHBondBlockSummaryCSVFile,
    ProteinLigandHBondCSVFile,
    ProteinRMSDBlockSummaryCSVFile,
    ProteinRMSDDataFile,
)
from amberstudio.primitives import dirpath_t

from amberscope.artifacts.analysis import (
    ScopeLigandPoseRMSDBlockSummaryCSVFile,
    ScopeLigandPoseRMSDDataFile,
    AnalysisReportHTML,
    ContactBarcodePlotPNG,
    ContactFrequencyBlockSummaryCSVFile,
    ContactFrequencySummaryCSVFile,
    LigandRotatableBondDihedralDiagramsCSVFile,
    LigandRotatableBondDihedralsCSVFile,
    ProLIFContactsCSVFile,
    ProLIFLigNetworkHTML,
    ProteinLigandSaltBridgeCSVFile,
    ProteinLigandWaterBridgeCSVFile,
    ScopeAnalysisManifestJSON,
    ScopeREMAcceptanceMatrixCSV,
    ScopeREMConvergenceCSV,
    ScopeREMDiffusionCSV,
    ScopeREMExchangeAcceptanceCSV,
    ScopeREMExchangeFluxCSV,
    ScopeREMOccupancyCSV,
    ScopeREMReplicaFlowCSV,
    ScopeREMReportHTML,
    ScopeREMRoundTripCSV,
    ScopeREMSummaryJSON,
    ScopeREMTraversalTimeCSV,
    ScopeREMWalkerDriftCSV,
    ScopeREMWalkerTrajectoryCSV,
    ScopeTrialReportHTML,
    ScopeTrialStatsCSV,
    ScopeTrialSummaryCSV,
    WatpocketCSVFile,
    WatpocketDrawPDB,
)

try:
    from amberstudio.worknodes import worknodehelper
    from amberstudio.worknodes.s3backup import BaseS3Backup, _require_s3_support
except ImportError:  # pragma: no cover - optional dependency
    BaseS3Backup = None  # type: ignore[assignment,misc]
    _require_s3_support = None  # type: ignore[assignment]
    worknodehelper = None  # type: ignore[assignment]

#: ``object`` stands in when ``BaseS3Backup`` is unimportable so the class below can
#: still be defined; ``_require_scope_s3_support`` then rejects construction.
_S3BackupBase: Any = BaseS3Backup if BaseS3Backup is not None else object

#: Whether the optional boto3/S3 stack is importable at all.
HAS_S3_SUPPORT: bool = BaseS3Backup is not None


def _worknode(cls: type) -> type:
    """Apply ``@worknodehelper`` -- but only when there is a real WorkNode to decorate.

    ``BaseS3Backup`` is deliberately undecorated, because ``@worknodehelper`` captures
    ``run``/``_run`` off the class it decorates; every concrete subclass applies it
    itself.  ``ScopeS3AnalysisBackup`` is such a subclass, so it must be decorated --
    except on the boto3-less path, where its base collapses to ``object`` and there is
    no ``run`` to wrap.  Decorating unconditionally would turn a missing optional
    dependency into an import-time crash.
    """
    if worknodehelper is None:  # pragma: no cover - optional dependency
        return cls
    return worknodehelper(
        file_exists=True,
        input_artifact_types=(BaseArtifact,),
        output_artifact_types=(BaseArtifact,),
    )(cls)


__all__ = (
    "BaseScopeS3AnalysisBackup",
    "ScopeS3AnalysisBackup",
    "ScopeRerunS3AnalysisBackup",
    "DEFAULT_ANALYSIS_ARTIFACT_TYPES",
    "DEFAULT_EXCLUDE_SUFFIXES",
    "HAS_S3_SUPPORT",
    "build_s3_analysis_node",
)

_MISSING_S3_MSG = (
    "ScopeS3AnalysisBackup requires boto3, which is not installed. Install it with: pip install amberscope[aws]"
)

#: amberscope's own analysis artifacts, sourced from
#: ``amberscope/artifacts/analysis/__init__.py``'s ``__all__``.
SCOPE_ANALYSIS_ARTIFACT_TYPES: tuple[Type[BaseArtifact], ...] = (
    ScopeAnalysisManifestJSON,
    ScopeTrialSummaryCSV,
    ScopeTrialStatsCSV,
    ScopeTrialReportHTML,
    ProLIFContactsCSVFile,
    ContactFrequencySummaryCSVFile,
    ContactFrequencyBlockSummaryCSVFile,
    ProteinLigandSaltBridgeCSVFile,
    ProteinLigandWaterBridgeCSVFile,
    LigandRotatableBondDihedralsCSVFile,
    LigandRotatableBondDihedralDiagramsCSVFile,
    ProLIFLigNetworkHTML,
    AnalysisReportHTML,
    ContactBarcodePlotPNG,
    WatpocketCSVFile,
    WatpocketDrawPDB,
    ScopeLigandPoseRMSDDataFile,
    ScopeLigandPoseRMSDBlockSummaryCSVFile,
    ScopeREMWalkerTrajectoryCSV,
    ScopeREMAcceptanceMatrixCSV,
    ScopeREMDiffusionCSV,
    ScopeREMOccupancyCSV,
    ScopeREMExchangeAcceptanceCSV,
    ScopeREMExchangeFluxCSV,
    ScopeREMReplicaFlowCSV,
    ScopeREMRoundTripCSV,
    ScopeREMTraversalTimeCSV,
    ScopeREMConvergenceCSV,
    ScopeREMWalkerDriftCSV,
    ScopeREMSummaryJSON,
    ScopeREMReportHTML,
)

#: amberstudio's RMSD / RMSF / HBond CSV and ``.dat`` outputs, which the amberscope
#: analysis flows wire alongside their own nodes.
AMBERSTUDIO_ANALYSIS_ARTIFACT_TYPES: tuple[Type[BaseArtifact], ...] = (
    LigandRMSDDataFile,
    LigandRMSDBlockSummaryCSVFile,
    ProteinRMSDDataFile,
    ProteinRMSDBlockSummaryCSVFile,
    BindingSiteRMSDDataFile,
    BindingSiteRMSDBlockSummaryCSVFile,
    BindingSiteRMSFCSVFile,
    BindingSiteRMSFBlockSummaryCSVFile,
    ProteinLigandHBondCSVFile,
    ProteinLigandHBondBlockSummaryCSVFile,
)

#: Default ``artifact_types`` allow-list for :class:`ScopeS3AnalysisBackup`.
DEFAULT_ANALYSIS_ARTIFACT_TYPES: tuple[Type[BaseArtifact], ...] = (
    SCOPE_ANALYSIS_ARTIFACT_TYPES + AMBERSTUDIO_ANALYSIS_ARTIFACT_TYPES
)

#: Suffixes that are never uploaded, regardless of which artifact carried them.
DEFAULT_EXCLUDE_SUFFIXES: tuple[str, ...] = (".nc", ".dcd", ".rst7", ".parm7")


def _require_scope_s3_support(node_logger: Optional[logging.Logger] = None) -> None:
    """Raise an actionable ``ImportError`` when the optional boto3/S3 stack is absent.

    Called from both ``__init__`` and ``_run``: unpickling restores state without
    calling ``__init__``, so only the ``_run`` check covers a pickled pipeline.
    """
    if BaseS3Backup is None or _require_s3_support is None:  # pragma: no cover - optional dependency
        if node_logger is not None:
            node_logger.error(_MISSING_S3_MSG)
        raise ImportError(_MISSING_S3_MSG)
    _require_s3_support(node_logger)


class BaseScopeS3AnalysisBackup(_S3BackupBase):  # type: ignore[misc]
    """Upload analysis outputs to S3 while never uploading trajectories.

    This class holds the whole implementation and is **undecorated**, exactly as
    ``BaseS3Backup`` is upstream: ``@worknodehelper`` captures ``run``/``_run`` off
    the class it decorates, and ``WorkNodeRegistryMeta`` refuses to let a WorkNode
    inherit from a *concrete* one ("Concrete WorkNodes are leaves").  So every
    concrete leaf below applies :func:`_worknode` itself, and none of them inherits
    it.  Do not "tidy" the duplicated decorators away.

    The split exists because a re-analysis run has to pin the backup **date** as well
    as the hash, and ``BaseS3Backup._current_date_str`` is a ``@staticmethod``.
    Overriding it needs a subclass; a subclass of a decorated leaf is rejected; hence
    a ``Base*`` in the middle.  See :class:`ScopeRerunS3AnalysisBackup`.

    Parameters
    ----------
    wnid : str
        Work node id.
    s3_url : str
        Destination ``s3://bucket/prefix`` URL.
    artifact_types : Sequence[type], optional
        Allow-list of artifact classes to consider.  Defaults to
        :data:`DEFAULT_ANALYSIS_ARTIFACT_TYPES`.  Pass an explicit sequence to
        widen or narrow it; the suffix guard still applies on top.
    exclude_suffixes : Sequence[str], default ``(".nc", ".dcd", ".rst7", ".parm7")``
        File suffixes that are dropped before staging, case-insensitively.  This
        is the guard that catches a trajectory reached through an allowed
        artifact's ``states`` / ``filepaths`` mapping.
    skippable : bool, default ``False``
        Pinned ``False`` here rather than left ``None``.  A ``None`` attribute is filled
        from the scheduler's ``skip_completed_nodes`` (default ``True``), and a skippable
        ``BaseS3Backup`` skips every entry whose node id + filenames already exist in S3
        for the sysname from *any* earlier run, regardless of hash or date -- so live
        reruns would publish groups without their analysis files.  Pass ``True`` to opt in.
    **kwargs
        Forwarded to :class:`~amberstudio.worknodes.s3backup.BaseS3Backup`.

    Examples
    --------
    >>> node = ScopeS3AnalysisBackup(  # doctest: +SKIP
    ...     "s3analysis_demo", s3_url="s3://my-bucket/analysis"
    ... )
    >>> node.exclude_suffixes  # doctest: +SKIP
    ('.nc', '.dcd', '.rst7', '.parm7')
    """

    def __init__(
        self,
        wnid: str,
        *args: Any,
        s3_url: str,
        artifact_types: Optional[Sequence[Type]] = None,
        exclude_suffixes: Sequence[str] = DEFAULT_EXCLUDE_SUFFIXES,
        **kwargs: Any,
    ) -> None:
        _require_scope_s3_support(None)
        # Never skippable unless a caller opts in.  Since amberstudio 574c362 a truthy
        # ``skippable`` makes ``BaseS3Backup._run`` probe ``S3Mover.list_keys`` and drop
        # every entry whose node id + filenames exist for this sysname from *any* prior
        # run, ignoring hash and date.  For analysis output that is wrong: a rerun would
        # publish a group with no analysis files, and an ``allow_overwrite=True`` rerun
        # would silently not overwrite.  Left as ``None``, the attribute is filled from
        # the scheduler's ``skip_completed_nodes`` (default ``True``) by ``worknodehelper``'s
        # run wrapper, which only consults the run kwarg when the node attribute is
        # ``None`` -- so pinning ``False`` here is what wins.  amberstudio's own production
        # S3 nodes default to ``skippable=False`` for the same reason.  An explicit
        # ``skippable=None`` is coerced too, or it would reopen the scheduler fill.
        kwargs["skippable"] = bool(kwargs.get("skippable"))
        super().__init__(
            wnid,
            *args,
            s3_url=s3_url,
            artifact_types=tuple(artifact_types) if artifact_types else DEFAULT_ANALYSIS_ARTIFACT_TYPES,
            **kwargs,
        )
        self.exclude_suffixes: tuple[str, ...] = tuple(suffix.lower() for suffix in exclude_suffixes)

    def _run(self, *, cwd: dirpath_t, sysname: str, **kwargs: Any) -> Any:
        # Unpickling skips ``__init__``, so the dependency check has to run here too.
        _require_scope_s3_support(getattr(self, "node_logger", None))
        return super()._run(cwd=cwd, sysname=sysname, **kwargs)

    def _is_excluded(self, filepath: Path) -> bool:
        """Return ``True`` when ``filepath`` carries an excluded suffix."""
        return filepath.suffix.lower() in self.exclude_suffixes

    def _collect_artifact_filepaths(self) -> list[tuple[str, Path]]:
        """Collect stageable paths, dropping every excluded suffix.

        This is the seam ``BaseS3Backup._plan_entries`` pulls its file list from (and
        ``_stage_entries`` then materializes only what was planned), so filtering here
        is what keeps an excluded file from ever being planned, staged or uploaded --
        and, with ``skippable=True``, from ever being probed for in S3.  It runs *after* the
        ``artifact_types`` allow-list, catching paths that reach the node nested
        inside an allowed artifact's ``states`` / ``filepaths`` mapping.
        """
        collected = super()._collect_artifact_filepaths()
        kept: list[tuple[str, Path]] = []
        for node_id, filepath in collected:
            if self._is_excluded(filepath):
                self.node_logger.info(
                    "Excluding %s from analysis backup (suffix %s is never uploaded, node %s).",
                    filepath,
                    filepath.suffix,
                    node_id,
                )
                continue
            kept.append((node_id, filepath))
        return kept + self._sibling_manifests(kept)

    def _sibling_manifests(self, collected: list[tuple[str, Path]]) -> list[tuple[str, Path]]:
        """Return the ``scope-manifest_*.json`` files beside the collected paths.

        Manifests are deliberately **not** output artifacts, so they never reach
        this node through ``input_artifacts`` and have to be picked up from disk.

        The reason they are not artifacts is worth stating, because making them
        artifacts is the obvious design and it is wrong: every analysis node
        emits one, and ``AnalysisHTMLReport`` is a fan-in over all of them, so
        ``BaseScheduler.get_output_from_ancestors`` fires its "ancestors which
        output the same artifacts" guard and the run dies before the report
        starts.  That guard already exempts ``RunConfigFile`` for exactly this
        reason -- a per-node sidecar every node emits is not a conflict -- but
        the exemption is a hardcoded amberstudio name, and teaching the platform
        about an amberscope class to work around it would be the wrong direction
        for a downstream package.  Keeping the manifest off the graph entirely
        costs nothing: nothing downstream consumes it in Python, and
        ``amberscope.analysis.load.discover`` reads it from the filesystem.
        """
        seen: set[Path] = set()
        found: list[tuple[str, Path]] = []
        for node_id, filepath in collected:
            directory = filepath.parent
            if directory in seen:
                continue
            seen.add(directory)
            for manifest in sorted(
                directory.glob(f"{ScopeAnalysisManifestJSON.prefix}_*{ScopeAnalysisManifestJSON.suffix}")
            ):
                if manifest.is_file():
                    found.append((node_id, manifest))
        if found:
            self.node_logger.info(f"Including {len(found)} analysis manifest(s) in the backup.")
        return found


@_worknode
class ScopeS3AnalysisBackup(BaseScopeS3AnalysisBackup):  # type: ignore[misc]
    """The analysis uploader a live run uses.  Unchanged name and behaviour.

    A concrete leaf: everything it does lives on
    :class:`BaseScopeS3AnalysisBackup`, which is the class to subclass.
    """


@_worknode
class ScopeRerunS3AnalysisBackup(BaseScopeS3AnalysisBackup):  # type: ignore[misc]
    """:class:`ScopeS3AnalysisBackup` with the backup date pinned to the source run.

    A re-analysis publishes into the same key grammar a live run writes, so a
    downstream reader cannot tell the difference.  That grammar is
    ``<sysname>-<hash>-<date>/``, and all three components have to be pinned for the
    group name to match:

    * ``sysname`` -- reproduced by naming the staged system directory after it.
    * ``hash`` -- already pinnable from outside, via ``BaseS3Backup(unique_hash=…)``.
      ``_run`` only overwrites it on the ``is None`` branch, so it survives pipeline
      attachment.
    * ``date`` -- **not** pinnable from outside, because ``_current_date_str`` is a
      ``@staticmethod``.  Hence this class.

    Half-pinning is worse than not pinning: ``jmc28-a1b2c3d4-<today>`` against a
    backup group of ``jmc28-a1b2c3d4-<then>`` shares the hash but is a *different*
    group, so any consumer keying on the whole group string breaks.  Reruns are
    distinguished through channels that are not the key grammar -- a ``rerun/``
    sub-prefix and S3 object metadata.

    ``_build_backup_name`` / ``_build_system_backup_name`` are deliberately **not**
    overridden.  They are called with every argument explicit, so leaving them
    untouched is what keeps the produced keys byte-identical to a live run's.

    Parameters
    ----------
    wnid : str
        Work node id.
    *args
        Forwarded to :class:`BaseScopeS3AnalysisBackup`.
    date_str : str, optional
        ``YYYY-MM-DD`` to stamp into every key.  ``None`` falls back to today, which
        makes the class behave exactly like :class:`ScopeS3AnalysisBackup`.
    **kwargs
        Forwarded to :class:`BaseScopeS3AnalysisBackup`.

    Notes
    -----
    ``date_str`` is a **plain string**, never a callable.  ``BaseS3Backup.__getstate__``
    copies ``self.__dict__`` verbatim, so stashing a ``lambda`` here -- the trick that
    works in a test that never pickles -- breaks the very first checkpoint write with
    a ``PicklingError``, at the end of a long free-energy run.  Regression test:
    ``tests/worknodes/test_s3analysis.py``.

    Examples
    --------
    >>> node = ScopeRerunS3AnalysisBackup(  # doctest: +SKIP
    ...     "scope_s3_analysis",
    ...     s3_url="s3://bucket/analysis/rerun",
    ...     unique_hash="a1b2c3d4",
    ...     date_str="2026-06-30",
    ... )
    >>> node._current_date_str()  # doctest: +SKIP
    '2026-06-30'
    """

    def __init__(
        self,
        wnid: str,
        *args: Any,
        date_str: Optional[str] = None,
        **kwargs: Any,
    ) -> None:
        super().__init__(wnid, *args, **kwargs)
        self.date_str: Optional[str] = date_str

    def _current_date_str(self) -> str:  # type: ignore[override]
        """Return the pinned date, or today's when none was pinned.

        Overrides a ``@staticmethod`` with an instance method.  That is legal --
        ``_run`` calls it as ``self._current_date_str()`` -- and it is the entire
        reason this class exists.
        """
        if self.date_str:
            return self.date_str
        return BaseScopeS3AnalysisBackup._current_date_str()


def build_s3_analysis_node(
    s3_analysis_url: Optional[str],
    *,
    wnid: str,
    flow_name: str,
    s3_mover: Optional[Any] = None,
    node_cls: Optional[type] = None,
    **kwargs: Any,
) -> Any:
    """Build the shared analysis-upload funnel, or ``None`` when no URL was given.

    The single place amberscope flows and :func:`~amberscope.injection.inject.inject_analysis`
    turn an ``s3_analysis_url`` into a node, so the guard-and-raise behaviour is
    identical everywhere.

    Parameters
    ----------
    s3_analysis_url : str or None
        Destination URL.  ``None`` means "create no node" and is the default across
        every caller, keeping the wiring backward compatible.
    wnid : str
        Work node id for the created funnel.
    flow_name : str
        Used only in the ``ImportError`` message.
    s3_mover : Any, optional
        Pre-built mover injected onto the node instead of constructing a real
        ``S3Mover`` on first upload.  This is amberscope's house style for keeping
        S3 out of the default test suite.
    node_cls : type, optional
        Which concrete leaf to build.  Defaults to :class:`ScopeS3AnalysisBackup`.
        A re-analysis run passes :class:`ScopeRerunS3AnalysisBackup` here, so it
        selects the pinned-date class without duplicating the boto3 guard above.
    **kwargs
        Forwarded to ``node_cls``.

    Returns
    -------
    BaseScopeS3AnalysisBackup or None

    Raises
    ------
    ImportError
        If a URL is given but boto3 / ``BaseS3Backup`` is unavailable.
    """
    if s3_analysis_url is None:
        return None
    if not HAS_S3_SUPPORT:  # pragma: no cover - optional dependency
        raise ImportError(
            f"ScopeS3AnalysisBackup required for {flow_name}. Install the dependency: pip install amberscope[aws]"
        )
    resolved_cls = node_cls if node_cls is not None else ScopeS3AnalysisBackup
    node = resolved_cls(wnid, s3_url=s3_analysis_url, **kwargs)
    if s3_mover is not None:
        node._s3_mover = s3_mover
    return node
