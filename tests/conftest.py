import json
import os
import shutil
import sys
from pathlib import Path

import pytest
from tests._workspace_harness import WorkspaceHarness, _sanitize_nodeid

TEST_INTEGRATION_ENV_VAR = "TEST_AMBERSCOPE_INTEGRATION"
SRC_PATH = Path(__file__).resolve().parents[1] / "src"

if str(SRC_PATH) not in sys.path:
    sys.path.insert(0, str(SRC_PATH))


def pytest_collection_modifyitems(config, items) -> None:
    skip_integration = pytest.mark.skip(reason=f"Set {TEST_INTEGRATION_ENV_VAR}=1 to run integration tests")
    run_integration = os.getenv(TEST_INTEGRATION_ENV_VAR) == "1"
    for item in items:
        if not run_integration and item.nodeid.startswith("tests/integration/"):
            item.add_marker(skip_integration)


def pytest_addoption(parser) -> None:
    parser.addoption(
        "--as-preserved-workspaces-file",
        default=None,
        help="Write preserved failed workspace paths as JSON to this file",
    )
    parser.addoption(
        "--keep",
        default=None,
        help="Move all test workspaces to this directory after the session completes",
    )


@pytest.hookimpl(tryfirst=True, hookwrapper=True)
def pytest_runtest_makereport(item, call):
    outcome = yield
    report = outcome.get_result()
    if report.when == "call":
        item._workspace_outcome = report.outcome


def pytest_terminal_summary(terminalreporter, config) -> None:
    preserved = getattr(terminalreporter._session, "_preserved_workspaces", [])
    if preserved:
        terminalreporter.write_sep("=", "Preserved failed workspaces")
        for nodeid, ws_path in preserved:
            terminalreporter.write_line(f"  {nodeid}\n    {ws_path}")
    kept = getattr(terminalreporter._session, "_kept_workspaces", [])
    if kept:
        terminalreporter.write_sep("=", "Kept workspaces")
        for nodeid, ws_path in kept:
            terminalreporter.write_line(f"  {nodeid}\n    {ws_path}")


def pytest_sessionfinish(session, exitstatus) -> None:
    keep_dir = session.config.getoption("--keep", default=None)
    if keep_dir is not None:
        kept = getattr(session, "_kept_workspaces", [])
        if kept:
            target = Path(keep_dir)
            target.mkdir(parents=True, exist_ok=True)
            for nodeid, ws_path in kept:
                src = Path(ws_path)
                if src.exists():
                    dst = target / _sanitize_nodeid(nodeid)
                    if dst.exists():
                        shutil.rmtree(dst)
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    shutil.move(str(src), str(dst))
    report_path = session.config.getoption("--as-preserved-workspaces-file", default=None)
    if report_path is None:
        return
    preserved = getattr(session, "_preserved_workspaces", [])
    report = {"preserved_workspaces": [{"nodeid": nid, "path": p} for nid, p in preserved]}
    Path(report_path).write_text(json.dumps(report, indent=2), encoding="utf-8")


@pytest.fixture
def workspace_harness(tmp_path_factory, request) -> WorkspaceHarness:
    return WorkspaceHarness(tmp_path_factory.getbasetemp(), request)


@pytest.fixture
def materialized_test_data(workspace_harness: WorkspaceHarness):
    return workspace_harness.materialize


@pytest.fixture
def pipeline_workspace(workspace_harness: WorkspaceHarness):
    return workspace_harness.pipeline_cwd
