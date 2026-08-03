"""Shared helpers for amberscope integration tests.

amberscope owns no alchemical benchmark data of its own, and
``codebase-docs/testing.md`` forbids creating anything under
``tests/data/integration/**`` without an explicit instruction.  These tests
therefore *read* the existing amberstudio fixture from the sibling worktree and
decompress it into ``tmp_path``.  When the sibling checkout is not present the
tests skip with a clear reason instead of materializing a snapshot.
"""

from __future__ import annotations

import bz2
import os
import shutil
from pathlib import Path

import pytest

#: Override with an explicit path when amberstudio is not a sibling worktree.
AMBERSTUDIO_DATA_ENV_VAR = "TEST_AMBERSCOPE_AMBERSTUDIO_DATA"

_AMBERSCOPE_ROOT = Path(__file__).resolve().parents[2]
_DEFAULT_AMBERSTUDIO_DATA = _AMBERSCOPE_ROOT.parent / "amberstudio" / "tests" / "data"


def amberstudio_integration_dir() -> Path:
    """Return amberstudio's ``tests/data/integration`` directory."""
    override = os.getenv(AMBERSTUDIO_DATA_ENV_VAR)
    base = Path(override) if override else _DEFAULT_AMBERSTUDIO_DATA
    return base / "integration"


def materialize_amberstudio_fixture(relpath: str, dest: Path) -> Path:
    """Copy an amberstudio integration fixture into ``dest``, decompressing ``*.bz2``.

    Parameters
    ----------
    relpath : str
        Path relative to amberstudio's ``tests/data/integration``, e.g.
        ``"lambda_t1_complex_abfeproduction/complex"``.
    dest : Path
        Destination directory; created if missing.

    Returns
    -------
    Path
        ``dest``.

    Raises
    ------
    pytest.skip.Exception
        If the amberstudio fixture is not available in this checkout.
    """
    source = amberstudio_integration_dir() / relpath
    if not source.is_dir():
        pytest.skip(
            f"amberstudio integration fixture '{relpath}' not found at {source}. "
            f"Set {AMBERSTUDIO_DATA_ENV_VAR} to amberstudio's tests/data directory. "
            "amberscope must not create its own snapshot (see codebase-docs/testing.md)."
        )
    dest.mkdir(parents=True, exist_ok=True)
    for entry in sorted(source.iterdir()):
        if not entry.is_file():
            continue
        if entry.suffix == ".bz2":
            target = dest / entry.name[: -len(".bz2")]
            target.write_bytes(bz2.decompress(entry.read_bytes()))
        else:
            shutil.copy(entry, dest / entry.name)
    return dest


@pytest.fixture
def abfe_complex_fixture(tmp_path: Path) -> Path:
    """Materialize ``lambda_t1_complex_abfeproduction/complex`` into ``tmp_path``."""
    return materialize_amberstudio_fixture("lambda_t1_complex_abfeproduction/complex", tmp_path / "fixture")
