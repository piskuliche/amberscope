"""Fixtures over :mod:`tests.rerun._backup_harness`."""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.rerun._backup_harness import FakeS3Client, FakeS3Mover, build_backup_tree, write_source_files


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
