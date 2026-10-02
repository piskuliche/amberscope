"""Shared ``S3Mover.list_keys`` behaviour for the test suite's fake movers.

amberstudio 574c362 made a *skippable* ``BaseS3Backup`` probe ``S3Mover.list_keys``
before staging, and drop every planned entry whose node id + filenames already exist
for the sysname.  amberscope pins ``skippable=False`` on its analysis uploader, so the
default path never probes -- but a caller may opt in, and a fake without ``list_keys``
would then die with ``AttributeError`` instead of exercising the opt-in path.  Every fake
mover therefore implements it, through the helpers here, with the real method's
contract: given ``s3://bucket/prefix`` (or a bare key prefix), return the bucket-relative
keys that *start with* the prefix -- a string prefix, not a directory -- and never a
directory marker.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Iterable


def key_of(remote: Any) -> str:
    """Strip ``s3://bucket/`` from a remote path; a bare key passes through unchanged."""
    text = str(remote)
    if text.startswith("s3://"):
        parts = text.split("/", 3)
        return parts[3] if len(parts) > 3 else ""
    return text.lstrip("/")


def filter_keys(keys: Iterable[str], remote_prefix: Any) -> list[str]:
    """Keep the keys under ``remote_prefix``, in order, dropping directory markers."""
    prefix = key_of(remote_prefix)
    return [key for key in keys if key.startswith(prefix) and not key.endswith("/")]


def keys_from_uploads(uploads: Iterable[tuple[Any, str]]) -> list[str]:
    """The object keys a sequence of ``(local_path, remote_path)`` uploads produced.

    ``S3Mover.upload`` of a directory writes one object per file beneath it, so a
    staged entry directory expands to ``<remote>/<relative file>`` keys.
    """
    keys: list[str] = []
    for local, remote in uploads:
        base = key_of(remote).rstrip("/")
        source = Path(local)
        if source.is_dir():
            keys.extend(
                f"{base}/{path.relative_to(source).as_posix()}" for path in sorted(source.rglob("*")) if path.is_file()
            )
        else:
            keys.append(base)
    return keys


def keys_under_root(root: Path) -> list[str]:
    """Every file below a directory-backed fake bucket, as a bucket-relative key."""
    root = Path(root)
    if not root.is_dir():
        return []
    return [path.relative_to(root).as_posix() for path in sorted(root.rglob("*")) if path.is_file()]
