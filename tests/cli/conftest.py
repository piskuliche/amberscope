"""Reuse the synthetic backup tree for the CLI tests."""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.rerun._backup_harness import build_backup_tree, write_source_files


@pytest.fixture
def backup_root(tmp_path: Path) -> Path:
    """A synthetic bucket root holding one two-trial run group."""
    build_backup_tree(tmp_path / "bucket", write_source_files(tmp_path / "_originals"))
    return tmp_path / "bucket"
