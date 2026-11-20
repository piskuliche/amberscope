"""Read amberscope's results back out of an amberstudio ``.h5`` results archive.

:class:`~amberscope.worknodes.resultsh5payload.ScopeResultsH5Payload` embeds one tier of the
analysis outputs under ``/attachments/amberscope/`` of the archive, consolidated into a handful of
members (see that module). This module is its inverse:

* :func:`read_results_h5` returns the members as they are stored -- one :class:`pandas.DataFrame`
  per consolidated CSV (``source_node`` and ``source_file`` leading the columns), the parsed JSON
  otherwise -- plus the group's attributes. That is the shape to query across trials.
* :func:`extract_results_h5` undoes the consolidation and writes every original file back under
  ``<directory>/<source_node>/<source_file>``, manifests included, so
  :func:`~amberscope.analysis.load.discover`, :func:`~amberscope.analysis.load.read_directory` and
  :mod:`amberscope.analysis.plot` work on an archive exactly as on a work directory. JSON files
  come back re-serialized, and CSVs re-quoted minimally: same rows and content, not necessarily
  the same bytes. A file the payload stored
  once for several sources (``scope-duplicates``) is written back at every one of them.

Both read the archive with ``netCDF4``, which amberstudio already requires; neither needs the
``edgembar`` reader.
"""

from __future__ import annotations

import csv
import io
import json
from pathlib import Path
from typing import Any, Union

import pandas as pd

__all__ = ("RESULTS_H5_NAMESPACE", "extract_results_h5", "read_results_h5", "results_h5_attrs")

#: The ``/attachments`` group amberscope writes. Mirrors ``ScopeResultsH5Payload.namespace``; kept
#: literal here so reading an archive never imports the work-node layer.
RESULTS_H5_NAMESPACE = "amberscope"

_ATTACHMENTS_GROUP = "attachments"
_DUPLICATES_MEMBER = "scope-duplicates"
_SOURCE_COLUMNS = ("source_node", "source_file")


def _open_group(dataset: Any, path: Path, namespace: str) -> Any:
    root = dataset.groups.get(_ATTACHMENTS_GROUP)
    group = None if root is None else root.groups.get(namespace)
    if group is None:
        raise KeyError(f"'{path}' has no /{_ATTACHMENTS_GROUP}/{namespace} group.")
    return group


def _attr(value: Any) -> Any:
    """netCDF attribute -> plain Python; JSON-encoded lists/dicts are decoded."""
    if hasattr(value, "item") and getattr(value, "ndim", 1) == 0:
        value = value.item()
    elif hasattr(value, "tolist"):
        value = value.tolist()
    if isinstance(value, str) and value[:1] in ("[", "{"):
        try:
            return json.loads(value)
        except json.JSONDecodeError:
            return value
    return value


def _members(path: Union[str, Path], namespace: str) -> tuple[dict[str, Any], dict[str, tuple[str, str, bytes]]]:
    """``(attrs, {member: (filename, media_type, bytes)})`` of one attachment group."""
    import netCDF4

    path = Path(path)
    with netCDF4.Dataset(path, "r") as dataset:
        group = _open_group(dataset, path, namespace)
        attrs = {key: _attr(group.getncattr(key)) for key in group.ncattrs()}
        members: dict[str, tuple[str, str, bytes]] = {}
        for name, variable in group.variables.items():
            variable.set_auto_mask(False)
            data = bytes(variable[:].tobytes()) if variable.size else b""
            members[name] = (str(variable.getncattr("filename")), str(variable.getncattr("media_type")), data)
    return attrs, members


def results_h5_attrs(path: Union[str, Path], namespace: str = RESULTS_H5_NAMESPACE) -> dict[str, Any]:
    """The attributes of ``/attachments/<namespace>`` (tier, versions, ``omitted``, ...).

    Raises
    ------
    KeyError
        If the archive carries no such group.
    """
    attrs, _ = _members(path, namespace)
    return attrs


def read_results_h5(
    path: Union[str, Path], namespace: str = RESULTS_H5_NAMESPACE
) -> dict[str, Union[pd.DataFrame, Any]]:
    """Read every embedded member of an archive, keyed by member name.

    Parameters
    ----------
    path : str or Path
        A ``ResultsH5Archive`` output (``*.h5``).
    namespace : str, default "amberscope"
        The attachment group to read.

    Returns
    -------
    dict
        ``{member: DataFrame}`` for CSV members, ``{member: parsed JSON}`` for JSON members, and
        the raw text for anything else. Each frame's ``attrs`` carry the member's ``filename``.

    Raises
    ------
    KeyError
        If the archive carries no ``/attachments/<namespace>`` group -- it predates embedding, or
        was built with ``results_h5="off"``.
    """
    _, members = _members(path, namespace)
    out: dict[str, Union[pd.DataFrame, Any]] = {}
    for name, (filename, media_type, data) in sorted(members.items()):
        text = data.decode("utf-8")
        if media_type == "text/csv":
            frame = pd.read_csv(io.StringIO(text)) if text.strip() else pd.DataFrame()
            frame.attrs["filename"] = filename
            out[name] = frame
        elif media_type == "application/json":
            out[name] = json.loads(text) if text.strip() else None
        else:
            out[name] = text
    return out


def _safe_part(part: str) -> str:
    """Refuse a path component that would escape the extraction directory."""
    if not part or part in (".", "..") or "/" in part or "\\" in part:
        raise ValueError(f"Refusing unsafe path component {part!r} in an archive member.")
    return part


def extract_results_h5(
    path: Union[str, Path], directory: Union[str, Path], namespace: str = RESULTS_H5_NAMESPACE
) -> Path:
    """Write the embedded outputs back as the files they were consolidated from.

    Every file lands at ``<directory>/<source_node>/<source_file>``. A consolidated CSV is split by
    ``source_file`` and loses its two leading columns, so the restored file has the producer's
    header and rows; a JSON-list member restores each record's ``content``. Existing files are
    overwritten.

    Returns
    -------
    Path
        ``directory``, for chaining into :func:`~amberscope.analysis.load.discover`.
    """
    root = Path(directory)
    root.mkdir(parents=True, exist_ok=True)
    _, members = _members(path, namespace)
    duplicates: list[Any] = []
    for name, (_filename, media_type, data) in sorted(members.items()):
        text = data.decode("utf-8")
        if not text.strip():
            continue
        if name == _DUPLICATES_MEMBER:
            duplicates = json.loads(text)
            continue
        if media_type == "text/csv":
            rows = list(csv.reader(io.StringIO(text)))
            header, body = rows[0], rows[1:]
            if tuple(header[:2]) != _SOURCE_COLUMNS:
                continue
            per_file: dict[tuple[str, str], list[list[str]]] = {}
            for row in body:
                per_file.setdefault((row[0], row[1]), []).append(row[2:])
            for (node, filename), file_rows in per_file.items():
                target = root / _safe_part(node) / _safe_part(filename)
                target.parent.mkdir(parents=True, exist_ok=True)
                buffer = io.StringIO()
                csv.writer(buffer, lineterminator="\n").writerows([header[2:], *file_rows])
                target.write_text(buffer.getvalue(), encoding="utf-8")
        elif media_type == "application/json":
            records = json.loads(text)
            if not isinstance(records, list):
                continue
            for record in records:
                if not isinstance(record, dict) or not set(_SOURCE_COLUMNS) <= record.keys():
                    continue
                target = root / _safe_part(str(record["source_node"])) / _safe_part(str(record["source_file"]))
                target.parent.mkdir(parents=True, exist_ok=True)
                content = record.get("content")
                body_text = content if isinstance(content, str) else json.dumps(content, indent=1) + "\n"
                target.write_text(body_text, encoding="utf-8")
    for record in duplicates if isinstance(duplicates, list) else []:
        if not isinstance(record, dict):
            continue
        source = root / _safe_part(str(record.get("same_as_node"))) / _safe_part(str(record.get("same_as_file")))
        target = root / _safe_part(str(record.get("source_node"))) / _safe_part(str(record.get("source_file")))
        if source.is_file():
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(source.read_bytes())
    return root
