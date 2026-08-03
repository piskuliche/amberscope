"""Integration test: ``ScopeStateSlice`` against a real ``LambdaMDRun`` output tree."""

from __future__ import annotations

from pathlib import Path

import pytest

from amberstudio.artifacts import (
    ArtifactContainer,
    ComplexProteinLigandMdoutStates,
    ComplexProteinLigandReferenceRestart,
    ComplexProteinLigandTopology,
    ComplexProteinLigandTrajectoryNC,
    ComplexProteinLigandTrajectoryNCStates,
)
from amberstudio.artifacts.baseartifact import BaseStatesFile
from amberstudio.primitives import WorkNodeRunningError
from amberstudio.artifacts.structure import BaseStructureReferenceFile
from amberstudio.artifacts.topology import BaseTopologyFile
from amberstudio.artifacts.trajectory import BaseTrajectoryFile

from amberscope.worknodes import ScopeStateSlice

pytestmark = pytest.mark.integration_test

SYSNAME = "jmc28"
EXPECTED_LAMBDAS = ("0.00000", "0.10000", "0.15000", "0.20000")


def _input_container(fixture: Path, *, with_mdout: bool = True, with_reference: bool = True) -> ArtifactContainer:
    artifacts = [
        ComplexProteinLigandTopology(fixture / f"complex_{SYSNAME}.parm7"),
        ComplexProteinLigandTrajectoryNCStates(fixture / f"complex_{SYSNAME}_0.00000.nc"),
    ]
    if with_mdout:
        mdout_states = ComplexProteinLigandMdoutStates(fixture / f"complex_{SYSNAME}_0.00000.mdout")
        # Stamped upstream by BaseLambdaMDWorkNode.fill_output_artifacts().
        mdout_states.stage = "vdw"
        mdout_states.trial = 1
        mdout_states.reverse = False
        artifacts.append(mdout_states)
    if with_reference:
        artifacts.append(ComplexProteinLigandReferenceRestart(fixture / f"complexref_{SYSNAME}.rst7"))
    return ArtifactContainer(SYSNAME, artifacts)


def test_fixture_exposes_the_expected_lambda_windows(abfe_complex_fixture: Path) -> None:
    states = ComplexProteinLigandTrajectoryNCStates(abfe_complex_fixture / f"complex_{SYSNAME}_0.00000.nc")
    assert tuple(sorted(states.keys())) == EXPECTED_LAMBDAS


@pytest.mark.parametrize(
    "state, expected_lambda",
    [("first", "0.00000"), ("last", "0.20000"), (0.15, "0.15000"), ("0.10000", "0.10000")],
)
def test_stateslice_emits_a_concrete_trajectory(
    abfe_complex_fixture: Path,
    tmp_path: Path,
    state: object,
    expected_lambda: str,
) -> None:
    node = ScopeStateSlice(wnid=f"scope_slice_{expected_lambda.replace('.', 'p')}", state=state)  # type: ignore[arg-type]
    result = node.run(_input_container(abfe_complex_fixture), cwd=tmp_path, sysname=SYSNAME)

    trajectory = result["BaseTrajectoryFile"]
    assert isinstance(trajectory, ComplexProteinLigandTrajectoryNC)
    assert isinstance(trajectory, BaseTrajectoryFile)
    assert not isinstance(trajectory, BaseStatesFile)
    assert Path(trajectory.filepath).name == f"complex_{SYSNAME}_{expected_lambda}.nc"
    assert Path(trajectory.filepath).parent == node.work_dir
    assert Path(trajectory.filepath).exists()


def test_stateslice_forwards_topology_and_reference(abfe_complex_fixture: Path, tmp_path: Path) -> None:
    node = ScopeStateSlice(wnid="scope_slice_forward", state="last")
    result = node.run(_input_container(abfe_complex_fixture), cwd=tmp_path, sysname=SYSNAME)

    topology = result["BaseTopologyFile"]
    reference = result["BaseStructureReferenceFile"]
    assert isinstance(topology, BaseTopologyFile)
    assert isinstance(reference, BaseStructureReferenceFile)
    for artifact in (topology, reference):
        assert Path(artifact.filepath).parent == node.work_dir
        assert Path(artifact.filepath).exists()

    # The slice is a complete analysis input on its own: exactly the three
    # artifact kinds every trajectory-analysis worknode declares.
    assert len(result) == 3


def test_stateslice_stamps_provenance(abfe_complex_fixture: Path, tmp_path: Path) -> None:
    node = ScopeStateSlice(wnid="scope_slice_stamp", state="last")
    result = node.run(_input_container(abfe_complex_fixture), cwd=tmp_path, sysname=SYSNAME)

    for key in ("BaseTrajectoryFile", "BaseTopologyFile", "BaseStructureReferenceFile"):
        artifact = result[key]
        assert artifact.stage == "vdw"
        assert artifact.trial == 1
        assert artifact.reverse is False
        assert artifact.lambda_value == "0.20000"
    assert node.lambda_value == "0.20000"


def test_stateslice_works_without_mdout_or_reference(abfe_complex_fixture: Path, tmp_path: Path) -> None:
    node = ScopeStateSlice(wnid="scope_slice_minimal", state="first")
    result = node.run(
        _input_container(abfe_complex_fixture, with_mdout=False, with_reference=False),
        cwd=tmp_path,
        sysname=SYSNAME,
    )

    trajectory = result["BaseTrajectoryFile"]
    assert trajectory.lambda_value == "0.00000"
    assert not hasattr(trajectory, "trial")
    assert "BaseStructureReferenceFile" not in result
    assert len(result) == 2


def test_stateslice_rejects_an_absent_lambda(abfe_complex_fixture: Path, tmp_path: Path) -> None:
    node = ScopeStateSlice(wnid="scope_slice_missing", state=0.42)
    # @worknodehelper re-raises the node's ValueError as a WorkNodeRunningError.
    with pytest.raises(WorkNodeRunningError, match="scope_slice_missing"):
        node.run(_input_container(abfe_complex_fixture), cwd=tmp_path, sysname=SYSNAME)
