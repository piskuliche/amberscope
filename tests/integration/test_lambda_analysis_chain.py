"""Integration test: ``ScopeStateSlice -> LigandRMSD -> ScopeTrialCollector``.

This is the whole point of amberscope's ``ScopeStateSlice``: an amberstudio
analysis worknode that declares ``(BaseTopologyFile, BaseTrajectoryFile)``
consuming ``LambdaMDRun`` output, end to end through a real ``Pipeline`` and
``ReferenceScheduler``.
"""

from __future__ import annotations

import csv
import shutil
from pathlib import Path

import pytest

from amberstudio import Pipeline
from amberstudio.artifacts.analysis import LigandRMSDDataFile
from amberstudio.flows import BaseFlow
from amberstudio.schedulers import ReferenceScheduler
from amberstudio.worknodes import LigandRMSD

from amberscope.artifacts.analysis import ScopeTrialStatsCSV, ScopeTrialSummaryCSV
from amberscope.worknodes import ScopeStateSlice, ScopeTrialCollector
from amberscope.worknodes.trialcollect import SUMMARY_HEADER

pytestmark = pytest.mark.integration_test

SYSNAME = "jmc28"


def _make_linear_flow(name: str, *nodes) -> BaseFlow:
    flow = BaseFlow(name)
    previous = flow.root
    for node in nodes:
        flow.dag.add_edge(previous, node)
        previous = node
    flow.dag.add_edge(previous, flow.leaf)
    return flow


@pytest.fixture
def pipeline_cwd(abfe_complex_fixture: Path, tmp_path: Path) -> Path:
    """Lay the decompressed fixture out as a single-system pipeline ``cwd``."""
    cwd = tmp_path / "pipeline_cwd"
    system_dir = cwd / SYSNAME
    system_dir.mkdir(parents=True)
    for entry in sorted(abfe_complex_fixture.iterdir()):
        if entry.is_file():
            shutil.copy(entry, system_dir / entry.name)
    return cwd


def _run(cwd: Path, flow: BaseFlow, name: str) -> Pipeline:
    pipeline = Pipeline(
        name,
        cwd=cwd,
        scheduler=ReferenceScheduler(max_cores=1, max_gpus=1, allow_gpu_oversubscription=True),
        ignore_checkpoint=True,
    )
    pipeline.append_flow(flow)
    pipeline.launch()
    return pipeline


def _read_csv(path: Path) -> tuple[list[str], list[list[str]]]:
    with path.open(newline="", encoding="utf-8") as handle:
        rows = list(csv.reader(handle))
    return rows[0], rows[1:]


def test_lambda_analysis_chain_end_to_end(pipeline_cwd: Path) -> None:
    state_slice = ScopeStateSlice(wnid="scope_slice_last", state="last")
    ligand_rmsd = LigandRMSD(
        "scope_ligand_rmsd_last",
        ligand_selection="resname LIG",
        fit_selection=None,
        reference_frame=0,
    )
    collector = ScopeTrialCollector(
        wnid="scope_trial_collect",
        provenance={
            "scope_ligand_rmsd_last": {"env": "complex", "trial": 1, "stage": "vdw", "lambda": "0.20000"},
        },
        skippable=False,
    )

    flow = _make_linear_flow("scope_chain", state_slice, ligand_rmsd, collector)
    pipeline = _run(pipeline_cwd, flow, "scope_chain")

    # The slice bridged the states hierarchy into a plain trajectory.
    slice_out = pipeline.artifacts[state_slice.id][SYSNAME]
    assert Path(slice_out["BaseTrajectoryFile"].filepath).name == f"complex_{SYSNAME}_0.20000.nc"
    assert "BaseTopologyFile" in slice_out

    # LigandRMSD -- an amberstudio node that cannot read *States artifacts --
    # consumed it without any change on the amberstudio side.
    rmsd_out = pipeline.artifacts[ligand_rmsd.id][SYSNAME]
    rmsd_dat = Path(rmsd_out[LigandRMSDDataFile.__name__].filepath)
    assert rmsd_dat.exists()

    collected = pipeline.artifacts[collector.id][SYSNAME]
    summary_path = Path(collected[ScopeTrialSummaryCSV.__name__].filepath)
    stats_path = Path(collected[ScopeTrialStatsCSV.__name__].filepath)
    assert summary_path.exists()
    assert stats_path.exists()

    header, rows = _read_csv(summary_path)
    assert header == list(SUMMARY_HEADER)
    assert rows, "expected at least one RMSD frame in the summary"
    assert all(row[0] == "complex" for row in rows)
    assert all(row[1] == "1" for row in rows)
    assert all(row[2] == "vdw" for row in rows)
    assert all(row[3] == "0.20000" for row in rows)
    assert {row[4] for row in rows} == {LigandRMSDDataFile.prefix}
    assert all(float(row[7]) >= 0.0 for row in rows)

    _stats_header, stats_rows = _read_csv(stats_path)
    assert len(stats_rows) == 1
    assert int(stats_rows[0][5]) == len(rows)
