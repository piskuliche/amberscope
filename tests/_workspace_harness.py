"""Per-test workspace harness for materializing compressed test datasets.

Provides ``MaterializedWorkspace``, ``PipelineWorkspace``, and
``TestWorkspaceHarness`` so that tests can request decompressed copies of
datasets stored under ``tests/data/`` without ad-hoc ``bz2`` helpers or
shell commands.

The canonical read-only source tree is ``tests/data/``.  ``*.bz2`` files
are decompressed in-place (dropping the ``.bz2`` suffix) into an isolated
per-test workspace rooted inside pytest's session base temp directory.
"""

from __future__ import annotations

import bz2
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Sequence

if TYPE_CHECKING:
    import pytest


TESTS_DATA_DIR = Path(__file__).resolve().parent / "data"
DATA_INTEGRATION_DIR = TESTS_DATA_DIR / "integration"


def require_executable(exe_name: str) -> None:
    import shutil as _shutil

    if _shutil.which(exe_name) is None:
        import pytest as _pytest

        _pytest.skip(f"Required executable '{exe_name}' not found in PATH")


def require_process_pool_support() -> None:
    import multiprocessing as mp

    try:
        _lock = mp.get_context().Lock()
        del _lock
    except PermissionError:
        import pytest as _pytest

        _pytest.skip("ProcessPool-backed tests require semaphore support in the runtime environment")


def require_pdb4amber() -> None:
    try:
        import pdb4amber  # noqa: F401
    except ImportError:
        import pytest as _pytest

        _pytest.skip("pdb4amber is not installed")


def require_prolif() -> None:
    try:
        import prolif  # noqa: F401
    except ImportError:
        import pytest as _pytest

        _pytest.skip("prolif is not installed")


def require_plotly() -> None:
    try:
        import plotly  # noqa: F401
    except ImportError:
        import pytest as _pytest

        _pytest.skip("plotly is not installed")


def require_matplotlib() -> None:
    try:
        import matplotlib  # noqa: F401
    except ImportError:
        import pytest as _pytest

        _pytest.skip("matplotlib is not installed")


@dataclass(frozen=True)
class MaterializedWorkspace:
    root: Path
    source_relpath: str

    def path(self, *parts: str) -> Path:
        return self.root.joinpath(*parts)


@dataclass(frozen=True)
class PipelineWorkspace:
    cwd: Path
    source_relpath: str
    systems: tuple[str, ...]

    def system_path(self, system_name: str) -> Path:
        return self.cwd / system_name

    def file_in(self, system_name: str, filename: str) -> Path:
        return self.cwd / system_name / filename


def _decompress_bz2_to_target(src_bz2: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    with bz2.open(src_bz2, "rb") as f_in:
        with open(dst, "wb") as f_out:
            shutil.copyfileobj(f_in, f_out)


def _copy_or_materialize_file(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    if src.suffix == ".bz2":
        _decompress_bz2_to_target(src, dst.with_suffix(""))
    else:
        shutil.copy2(src, dst)


def _materialize_tree(src_root: Path, dst_root: Path, relpath: str) -> Path:
    src_dir = src_root / relpath
    if not src_dir.is_dir():
        raise FileNotFoundError(f"Dataset directory not found: {src_dir}  (looked under {src_root})")
    dst_dir = dst_root / relpath
    dst_dir.mkdir(parents=True, exist_ok=True)
    for item in sorted(src_dir.rglob("*")):
        if item.is_file():
            rel = item.relative_to(src_dir)
            _copy_or_materialize_file(item, dst_dir / rel)
    return dst_dir


def _discover_system_dirs(dataset_root: Path) -> list[str]:
    return sorted(p.name for p in dataset_root.iterdir() if p.is_dir() and not p.name.startswith((".", "__")))


def _sanitize_nodeid(nodeid: str) -> str:
    file_part, _, rest = nodeid.partition("::")
    if rest:
        segments = rest.split("::")
    else:
        segments = []
    file_path = file_part.replace(" ", "_")
    clean_segments = [s.replace("[", "_").replace("]", "_").replace("/", "_").replace(" ", "_") for s in segments]
    parts = [file_path] + clean_segments
    return "/".join(parts)


class WorkspaceHarness:
    def __init__(self, base_path: Path, request: pytest.FixtureRequest) -> None:
        self._request = request
        nodeid = request.node.nodeid
        ws_name = _sanitize_nodeid(nodeid)
        self._workspace_root = base_path / ".ws" / ws_name
        self._workspace_root.mkdir(parents=True, exist_ok=True)
        self._preserve_on_failure()
        self._register_for_keep()

    @property
    def workspace_root(self) -> Path:
        return self._workspace_root

    def materialize(self, dataset_relpath: str) -> MaterializedWorkspace:
        dst = _materialize_tree(TESTS_DATA_DIR, self._workspace_root, dataset_relpath)
        return MaterializedWorkspace(root=dst, source_relpath=dataset_relpath)

    def pipeline_cwd(
        self,
        dataset_relpath: str,
        *,
        systems: Sequence[str] | None = None,
    ) -> PipelineWorkspace:
        src_base = TESTS_DATA_DIR / dataset_relpath
        if not src_base.is_dir():
            raise FileNotFoundError(f"Dataset directory not found: {src_base}  (looked under {TESTS_DATA_DIR})")
        if systems is None:
            systems = _discover_system_dirs(src_base)
        cwd_dir = self._workspace_root / "pipeline_cwd"
        cwd_dir.mkdir(parents=True, exist_ok=True)
        for sys_name in systems:
            _materialize_tree(src_base, cwd_dir, sys_name)
        return PipelineWorkspace(
            cwd=cwd_dir,
            source_relpath=dataset_relpath,
            systems=tuple(systems),
        )

    def _preserve_on_failure(self) -> None:
        ws_root = self._workspace_root
        node = self._request.node

        def _cleanup() -> None:
            outcome = getattr(node, "_workspace_outcome", None)
            if outcome == "failed":
                session = node.session
                if not hasattr(session, "_preserved_workspaces"):
                    session._preserved_workspaces = []
                session._preserved_workspaces.append((node.nodeid, str(ws_root)))

        self._request.addfinalizer(_cleanup)

    def _register_for_keep(self) -> None:
        keep_dir = self._request.config.getoption("--keep", default=None)
        if keep_dir is None:
            return
        session = self._request.node.session
        if not hasattr(session, "_kept_workspaces"):
            session._kept_workspaces = []
        session._kept_workspaces.append((self._request.node.nodeid, str(self._workspace_root)))
