"""Write and read the per-worknode analysis manifest.

What the manifest is for
------------------------

An analysis work directory is a pile of ``.csv``, ``.dat``, ``.png``, ``.html``
and ``.pdb`` files whose meaning lives entirely in the Python classes that wrote
them.  Anything outside the running pipeline -- a notebook, a downstream report,
a colleague with an S3 prefix and no amberscope install -- has to guess the
encoding from the suffix and the column semantics from the header, which is
exactly the guessing that
:mod:`amberscope.analysis.schema` exists to abolish.

The manifest is that schema, serialized next to the files it describes.  Its
content is derived **entirely** from the emitting node's output
:class:`~amberstudio.artifacts.baseartifact.ArtifactContainer` and from
:data:`~amberscope.analysis.schema.SCHEMAS`.  There is deliberately no
per-node knowledge in this module: adding a `SCHEMAS` entry is the only action
needed to make a new artifact fully described in every manifest.

Why ``node_id`` is in the filename
----------------------------------

Every analysis node emits a manifest, and every analysis node's outputs travel
to ``flow.leaf`` -- a ``WorkNodeDummy``, which copies **every** input artifact
into one work directory.  With a bare ``scope-manifest_<sysname>.json`` the
roughly eight analysis nodes of a single system would each write the same
basename and silently overwrite one another, leaving a run that looks like it
produced one manifest when what survived is an arbitrary single node's.

That is the identical failure
:meth:`~amberscope.worknodes.analysis.report.AnalysisHTMLReport.resolve_output_html_name`
fixed for ``analysis-report_<sysname>.html`` by folding a disambiguating label
into the stem.  This module mirrors it: the stem carries ``sysname`` *and*
``node_id``, while ``(prefix, suffix)`` is untouched, so
``ArtifactRegistry.create_instance_by_filename`` still resolves the name back to
:class:`~amberscope.artifacts.analysis.manifest.ScopeAnalysisManifestJSON`.

Determinism
-----------

``files`` is sorted by ``path`` and every key is emitted in a fixed order, so
two runs over the same container produce byte-identical documents.  A manifest
that reordered between runs would make diffs -- the main thing a machine-readable
description is good for -- useless.

Examples
--------
>>> from pathlib import Path  # doctest: +SKIP
>>> path = write_manifest(node.work_dir, outputs, sysname="sysA", node_id=node.id)  # doctest: +SKIP
>>> read_manifest(path)["amberscope_manifest"]  # doctest: +SKIP
1
"""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from typing import Any, Iterable, Iterator, Optional

from amberstudio.artifacts import ArtifactContainer, BaseArtifact
from amberstudio.primitives import dirpath_t, filepath_t

from amberscope.analysis.schema import metric_name, schema_for
from amberscope.artifacts.analysis import ScopeAnalysisManifestJSON

__all__ = (
    "MANIFEST_VERSION",
    "manifest_name",
    "read_manifest",
    "write_manifest",
)

logger = logging.getLogger(__name__)

#: Version of the manifest document format.  :func:`read_manifest` refuses any
#: other value rather than silently mis-reading a future layout.
MANIFEST_VERSION = 1

#: The key carrying :data:`MANIFEST_VERSION`.  Named after the package so a
#: manifest is self-identifying when it turns up in a directory of loose JSON.
_VERSION_KEY = "amberscope_manifest"

#: Artifact attributes that may carry filesystem paths, in the same order
#: ``S3Backup._artifact_path_sources`` walks them.  ``states`` / ``filepaths``
#: are containers, so the walk below recurses into them.
_PATH_ATTRS = ("filepath", "parent_filepath", "states", "filepaths")


def manifest_name(sysname: str, node_id: str) -> str:
    """Return the manifest filename for one system and one work node.

    Parameters
    ----------
    sysname : str
        The system the emitting node ran for.
    node_id : str
        The emitting work node's id.  It is **load-bearing**, not decorative:
        see the module docstring for the ``WorkNodeDummy`` clobber it prevents.

    Returns
    -------
    str
        ``"scope-manifest_{sysname}_{node_id}.json"``.

    Examples
    --------
    >>> manifest_name("sysA", "hbonds_t1")
    'scope-manifest_sysA_hbonds_t1.json'
    """
    prefix = ScopeAnalysisManifestJSON.prefix
    suffix = ScopeAnalysisManifestJSON.suffix
    return f"{prefix}_{sysname}_{node_id}{suffix}"


def _iter_paths(value: Any, seen: Optional[set[int]] = None) -> Iterator[Path]:
    """Yield every :class:`~pathlib.Path` reachable from ``value``.

    Mirrors ``S3Backup._extract_paths``: an artifact may hold its paths directly
    on ``filepath`` or nested inside a ``states`` / ``filepaths`` mapping, and a
    manifest that only looked at ``filepath`` would omit real files.
    """
    if seen is None:
        seen = set()
    if id(value) in seen:
        return
    seen.add(id(value))
    if isinstance(value, Path):
        yield value
    elif isinstance(value, str):
        candidate = Path(value)
        if candidate.is_file():
            yield candidate
    elif isinstance(value, dict):
        for nested in value.values():
            yield from _iter_paths(nested, seen)
    elif isinstance(value, (list, tuple, set)):
        for nested in value:
            yield from _iter_paths(nested, seen)


def _artifact_paths(artifact: BaseArtifact) -> Iterator[Path]:
    """Yield every path ``artifact`` points at, in attribute-declaration order."""
    seen: set[int] = set()
    for attr in _PATH_ATTRS:
        value = getattr(artifact, attr, None)
        if value is None:
            continue
        yield from _iter_paths(value, seen)


def _columns_payload(schema: Any) -> list[dict[str, str]]:
    """Serialize a schema's declared columns, preserving declaration order."""
    return [
        {
            "name": column.name,
            "unit": column.unit,
            "label": column.label,
            "role": column.role,
        }
        for column in schema.columns
    ]


def _metrics_payload(schema: Any, prefix: str) -> list[dict[str, Any]]:
    """Serialize a schema's trial metrics under the artifact's ``prefix``.

    The ``name`` is built with :func:`~amberscope.analysis.schema.metric_name`,
    so a manifest reader sees exactly the metric names
    :class:`~amberscope.worknodes.trialcollect.ScopeTrialCollector` emits into
    ``ScopeTrialSummaryCSV``.
    """
    return [
        {
            "name": metric_name(prefix, metric),
            "unit": metric.unit,
            "label": metric.label,
            "per_frame": metric.per_frame,
        }
        for metric in schema.metrics
    ]


def _file_entry(artifact: BaseArtifact, path: Path, base_dir: Path) -> dict[str, Any]:
    """Describe one emitted file, deriving everything it can from ``SCHEMAS``.

    An artifact with no declared schema still gets an entry -- with ``dialect``,
    ``row_scope`` and ``content_type`` set to ``None`` and no columns or metrics
    -- and a warning naming it.  Omitting the file would hide the gap; the
    warning is what makes it a required follow-up.
    """
    artifact_type = type(artifact)
    prefix = str(getattr(artifact_type, "prefix", "") or "")
    entry: dict[str, Any] = {
        "path": os.path.relpath(path, base_dir),
        "artifact": artifact_type.__name__,
        "prefix": prefix or None,
        "dialect": None,
        "row_scope": None,
        "content_type": None,
        "columns": [],
        "metrics": [],
    }
    schema = schema_for(artifact)
    if schema is None:
        logger.warning(
            "No SCHEMAS entry for %s (%s); described in the manifest with nulls. "
            "Add one to amberscope.analysis.schema.",
            artifact_type.__name__,
            entry["path"],
        )
        return entry
    entry["dialect"] = schema.dialect
    entry["row_scope"] = schema.row_scope
    entry["content_type"] = schema.content_type
    entry["columns"] = _columns_payload(schema)
    entry["metrics"] = _metrics_payload(schema, prefix)
    return entry


def _file_entries(container: Iterable[BaseArtifact], base_dir: Path, skip: Path) -> list[dict[str, Any]]:
    """Build the deterministic ``files`` list for ``container``."""
    entries: dict[str, dict[str, Any]] = {}
    for artifact in container:
        for path in _artifact_paths(artifact):
            resolved = Path(path).resolve()
            if resolved == skip:
                # A re-run finds its own previous manifest in the work dir; the
                # manifest never describes itself.
                continue
            entry = _file_entry(artifact, resolved, base_dir)
            entries.setdefault(str(entry["path"]), entry)
    return [entries[key] for key in sorted(entries)]


def write_manifest(
    work_dir: dirpath_t,
    container: ArtifactContainer,
    *,
    sysname: str,
    node_id: str,
) -> Path:
    """Write the analysis manifest for one work node's outputs.

    Parameters
    ----------
    work_dir : dirpath_t
        Directory the manifest is written into.  Every ``path`` in the document
        is expressed relative to it, so the directory can be copied, archived or
        uploaded to S3 and the manifest still resolves.
    container : ArtifactContainer
        The node's *output* artifacts.  Every file any of them points at gets an
        entry -- including opaque ones (PNG / HTML / PDB), which are described by
        ``content_type`` and carry no columns or metrics.  They are described,
        never converted.
    sysname : str, keyword-only
        The system the node ran for; recorded as ``"sysname"``.
    node_id : str, keyword-only
        The emitting node's id; recorded as ``"worknode"`` *and* folded into the
        filename.  See the module docstring.

    Returns
    -------
    pathlib.Path
        The written manifest path.

    Notes
    -----
    The output is deterministic: ``files`` is sorted by ``path``, and every
    mapping is emitted with a fixed key order.

    Examples
    --------
    >>> write_manifest(node.work_dir, outputs, sysname="sysA", node_id=node.id)  # doctest: +SKIP
    PosixPath('.../scope-manifest_sysA_hbonds_t1.json')
    """
    base_dir = Path(work_dir).resolve()
    manifest_path = base_dir / manifest_name(sysname, node_id)
    payload = {
        _VERSION_KEY: MANIFEST_VERSION,
        "sysname": sysname,
        "worknode": node_id,
        "files": _file_entries(container, base_dir, manifest_path),
    }
    manifest_path.write_text(json.dumps(payload, indent=2, sort_keys=False) + "\n", encoding="utf-8")
    return manifest_path


def read_manifest(path: filepath_t) -> dict[str, Any]:
    """Read a manifest, rejecting any document this version cannot interpret.

    Parameters
    ----------
    path : filepath_t
        Path to a ``scope-manifest_*.json`` document.

    Returns
    -------
    dict
        The parsed document.

    Raises
    ------
    ValueError
        If the file is not a JSON object, or its ``"amberscope_manifest"``
        version is missing or is not :data:`MANIFEST_VERSION`.  Failing loudly
        here is the point: a silently mis-read manifest would hand a caller
        column semantics that do not match the file on disk.

    Examples
    --------
    >>> read_manifest(path)["worknode"]  # doctest: +SKIP
    'hbonds_t1'
    """
    manifest_path = Path(path)
    document = json.loads(manifest_path.read_text(encoding="utf-8"))
    if not isinstance(document, dict):
        err_msg = (
            f"{manifest_path} is not an amberscope manifest: expected a JSON object, got {type(document).__name__}."
        )
        raise ValueError(err_msg)
    version = document.get(_VERSION_KEY)
    if version != MANIFEST_VERSION:
        err_msg = (
            f"{manifest_path} declares {_VERSION_KEY}={version!r}, but this amberscope "
            f"understands only {_VERSION_KEY}=={MANIFEST_VERSION}."
        )
        raise ValueError(err_msg)
    return document
