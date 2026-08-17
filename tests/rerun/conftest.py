"""Fixtures over :mod:`tests.rerun._backup_harness`."""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.rerun._backup_harness import (
    FakeS3Client,
    FakeS3Mover,
    build_backup_tree,
    build_cbfe_backup_tree,
    write_source_files,
)


@pytest.fixture
def source_files(tmp_path: Path) -> Path:
    """A directory holding the uncompressed originals every backup node is built from."""
    return write_source_files(tmp_path / "_originals")


@pytest.fixture
def backup_root(tmp_path: Path, source_files: Path) -> Path:
    """A synthetic bucket root holding one two-trial run group."""
    build_backup_tree(tmp_path / "bucket", source_files)
    return tmp_path / "bucket"


@pytest.fixture
def s3_client(backup_root: Path) -> FakeS3Client:
    return FakeS3Client(backup_root)


@pytest.fixture
def s3_mover(backup_root: Path) -> FakeS3Mover:
    return FakeS3Mover(backup_root)


@pytest.fixture
def cbfe_backup_root(tmp_path: Path) -> Path:
    """A synthetic bucket root holding one CBFE run group: ``complex``, ``binder_src``
    and ``binder_dst`` legs, convention-A node ids, one trial each.

    Separate from :func:`backup_root`: it needs leg-appropriate (``complex_`` vs.
    ``binder_``) content so staging a ``binder_src``/``binder_dst`` partition
    actually succeeds -- see :func:`~tests.rerun._backup_harness.build_cbfe_backup_tree`.
    """
    build_cbfe_backup_tree(tmp_path / "cbfe_bucket", tmp_path / "_cbfe_originals")
    return tmp_path / "cbfe_bucket"
