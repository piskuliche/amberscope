from __future__ import annotations

import io
import logging
import shutil
import tarfile
from pathlib import Path
from typing import Any

import pytest
import yaml
import zstandard as zstd

from tests._workspace_harness import require_prolif

from amberscope.flows import trajectoryanalysis as ta

from tests._s3_fakes import filter_keys


class _FakeS3URL:
    def __init__(self, bucket: str, key: str, full_url: str):
        self.bucket = bucket
        self.key = key
        self.full_url = full_url

    @classmethod
    def parse(cls, value: str) -> "_FakeS3URL":
        assert value.startswith("s3://")
        bucket, key = value[5:].split("/", 1)
        return cls(bucket=bucket, key=key, full_url=value)


class _FakePaginator:
    def __init__(self, keys: list[str]):
        self._keys = keys

    def paginate(self, Bucket: str, Prefix: str):
        contents = [{"Key": key} for key in self._keys if key.startswith(Prefix)]
        yield {"Contents": contents}


class _FakeS3Client:
    def __init__(self, keys: list[str]):
        self._keys = keys

    def get_paginator(self, name: str) -> _FakePaginator:
        assert name == "list_objects_v2"
        return _FakePaginator(self._keys)


class _FakeS3Mover:
    def __init__(self, archive_map: dict[str, Path], keys: list[str]):
        self.archive_map = archive_map
        self.s3_client = _FakeS3Client(keys)

    def download(self, remote_path: str, local_path: str, logger=None, mode: str = "copy", **kwargs) -> None:
        assert mode == "copy"
        shutil.copy2(self.archive_map[remote_path], local_path)

    def list_keys(self, remote_prefix: Any, logger: Any = None) -> list[str]:
        """``S3Mover.list_keys`` over the same keys the fake client lists."""
        del logger
        return filter_keys(self.s3_client._keys, remote_prefix)


class _FakePipeline:
    launch_records: list[dict] = []

    def __init__(self, name: str, cwd: Path, scheduler, ignore_checkpoint: bool, validate_checkpoint: bool):
        self.name = name
        self.cwd = Path(cwd)
        self.scheduler = scheduler
        self.ignore_checkpoint = ignore_checkpoint
        self.validate_checkpoint = validate_checkpoint
        self.flow = None

    def append_flow(self, flow) -> None:
        self.flow = flow

    def launch(self) -> None:
        assert self.flow is not None
        system_dirs = sorted([path for path in self.cwd.iterdir() if path.is_dir()])
        assert len(system_dirs) == 1
        system_dir = system_dirs[0]
        artifact_map_path = system_dir / "artifactmap.yaml"
        artifact_map = yaml.safe_load(artifact_map_path.read_text(encoding="utf-8"))

        leaf_node = next(node for node in self.flow.dag.nodes if node.id.startswith("leaf_"))
        leaf_dir = system_dir / leaf_node.id
        leaf_dir.mkdir(parents=True, exist_ok=True)

        report_node = next((node for node in self.flow.dag.nodes if type(node).__name__ == "AnalysisHTMLReport"), None)
        if report_node is not None:
            report_path = leaf_dir / report_node.resolve_output_html_name(system_dir.name)
            report_path.write_text("<html>fake report</html>", encoding="utf-8")
            report_name = report_node.resolve_output_html_name(system_dir.name)
        else:
            (leaf_dir / "protein-rmsd.dat").write_text("# frame time_ps protein_rmsd_angstrom\n", encoding="utf-8")
            (leaf_dir / "binding-site-rmsd.dat").write_text(
                "# frame time_ps binding_site_rmsd_angstrom\n", encoding="utf-8"
            )
            report_name = None

        _FakePipeline.launch_records.append(
            {
                "pipeline_name": self.name,
                "flow_name": self.flow.name,
                "artifact_map": artifact_map,
                "report_name": report_name,
            }
        )


class _FakeWatpocket:
    def __init__(self, wnid: str, *args, **kwargs):
        del args, kwargs
        self.id = wnid


def _write_tar_zst_single_file(source_name: str, content: bytes, output_path: Path) -> None:
    cctx = zstd.ZstdCompressor(level=3)
    with open(output_path, "wb") as f_out:
        with cctx.stream_writer(f_out) as compressor:
            with tarfile.open(fileobj=compressor, mode="w") as inner_tar:
                tar_info = tarfile.TarInfo(name=source_name)
                tar_info.size = len(content)
                inner_tar.addfile(tar_info, io.BytesIO(content))


def _make_s3_backup_archive(archive_path: Path) -> None:
    topology_tar_zst = archive_path.parent / "complex_trial.parm7.tar.zst"
    _write_tar_zst_single_file("complex_trial.parm7", b"parm7", topology_tar_zst)

    with tarfile.open(archive_path, mode="w") as archive:
        archive.add(
            topology_tar_zst,
            arcname="filterout_complex_trajs_backup_t1_abfeproduction/complex_trial.parm7.tar.zst",
        )

        for lambda_label in ("0.00000", "1.00000"):
            payload = f"trajectory-{lambda_label}".encode("utf-8")
            tar_info = tarfile.TarInfo(name=f"endpoint_complexfilter_t1_abfeproduction/complex_trial_{lambda_label}.nc")
            tar_info.size = len(payload)
            archive.addfile(tar_info, io.BytesIO(payload))


def _make_apo_backup_archive(archive_path: Path) -> None:
    topology_tar_zst = archive_path.parent / "complex_trial.parm7.tar.zst"
    _write_tar_zst_single_file("complex_trial.parm7", b"complex-parm7", topology_tar_zst)

    with tarfile.open(archive_path, mode="w") as archive:
        archive.add(
            topology_tar_zst,
            arcname="filterout_complex_trajs_backup_t1_abfeproduction/complex_trial.parm7.tar.zst",
        )

        for lambda_label in ("0.00000", "1.00000"):
            payload = f"complex-trajectory-{lambda_label}".encode("utf-8")
            tar_info = tarfile.TarInfo(name=f"endpoint_complexfilter_t1_abfeproduction/complex_trial_{lambda_label}.nc")
            tar_info.size = len(payload)
            archive.addfile(tar_info, io.BytesIO(payload))


def test_s3_tar_zeke_analysis_runner_stages_trial_and_cleans_inputs(tmp_path: Path, monkeypatch) -> None:
    require_prolif()
    archive_path = tmp_path / "systemA_backup.tar"
    _make_s3_backup_archive(archive_path)
    archive_url = "s3://bucket/results/systemA_backup.tar"

    fake_mover = _FakeS3Mover({archive_url: archive_path}, ["results/systemA_backup.tar"])
    _FakePipeline.launch_records.clear()

    monkeypatch.setattr(ta, "S3URL", _FakeS3URL)
    monkeypatch.setattr(ta, "S3Mover", object())
    monkeypatch.setattr(ta, "Pipeline", _FakePipeline)
    monkeypatch.setattr(ta, "Watpocket", _FakeWatpocket)

    runner = ta.S3TarZekeAnalysisRunner(
        s3_url="s3://bucket/results",
        output_root=tmp_path / "outputs",
        s3_mover=fake_mover,
        analysis_flow_kwargs={"ligand_selection": "resname LIG"},
    )

    report_paths = runner.run()

    assert report_paths == [
        tmp_path / "outputs" / "systemA_backup" / "trial_1" / "leaf_trajanalysis_t1" / "analysis-report_t1.html"
    ]
    assert report_paths[0].is_file()

    final_trial_dir = tmp_path / "outputs" / "systemA_backup" / "trial_1"
    assert not (final_trial_dir / "__inputs__").exists()
    assert not (final_trial_dir / "artifactmap.yaml").exists()
    assert not (tmp_path / "outputs" / "systemA_backup" / "__staging__").exists()
    assert not (tmp_path / "outputs" / "systemA_backup" / "__trial_stage__").exists()

    assert len(_FakePipeline.launch_records) == 1
    artifact_entries = _FakePipeline.launch_records[0]["artifact_map"]["artifacts"]
    assert artifact_entries[0]["class"] == "ComplexProteinLigandTopology"
    assert artifact_entries[1]["class"] == "ComplexProteinLigandTrajectoryNC"
    assert artifact_entries[1]["file"].endswith("complex_trial_0.00000.nc")
    assert _FakePipeline.launch_records[0]["report_name"] == "analysis-report_t1.html"


def test_s3_tar_zeke_analysis_runner_supports_highest_endpoint_selection(tmp_path: Path, monkeypatch) -> None:
    require_prolif()
    archive_path = tmp_path / "systemB_backup.tar"
    _make_s3_backup_archive(archive_path)
    archive_url = "s3://bucket/results/systemB_backup.tar"

    fake_mover = _FakeS3Mover({archive_url: archive_path}, ["results/systemB_backup.tar"])
    _FakePipeline.launch_records.clear()

    monkeypatch.setattr(ta, "S3URL", _FakeS3URL)
    monkeypatch.setattr(ta, "S3Mover", object())
    monkeypatch.setattr(ta, "Pipeline", _FakePipeline)
    monkeypatch.setattr(ta, "Watpocket", _FakeWatpocket)

    runner = ta.S3TarZekeAnalysisRunner(
        s3_url="s3://bucket/results",
        output_root=tmp_path / "outputs",
        endpoint_selector="highest",
        s3_mover=fake_mover,
    )

    runner.run()

    artifact_entries = _FakePipeline.launch_records[0]["artifact_map"]["artifacts"]
    assert artifact_entries[1]["file"].endswith("complex_trial_1.00000.nc")


def test_s3_tar_zeke_analysis_runner_skips_existing_archive_directory(tmp_path: Path, monkeypatch) -> None:
    archive_path = tmp_path / "systemC_backup.tar"
    _make_s3_backup_archive(archive_path)
    archive_url = "s3://bucket/results/systemC_backup.tar"

    fake_mover = _FakeS3Mover({archive_url: archive_path}, ["results/systemC_backup.tar"])
    _FakePipeline.launch_records.clear()

    existing_report = (
        tmp_path / "outputs" / "systemC_backup" / "trial_1" / "leaf_trajanalysis_t1" / "analysis-report_t1.html"
    )
    existing_report.parent.mkdir(parents=True, exist_ok=True)
    existing_report.write_text("<html>existing report</html>", encoding="utf-8")

    monkeypatch.setattr(ta, "S3URL", _FakeS3URL)
    monkeypatch.setattr(ta, "S3Mover", object())
    monkeypatch.setattr(ta, "Pipeline", _FakePipeline)
    monkeypatch.setattr(ta, "Watpocket", _FakeWatpocket)

    runner = ta.S3TarZekeAnalysisRunner(
        s3_url="s3://bucket/results",
        output_root=tmp_path / "outputs",
        s3_mover=fake_mover,
    )

    report_paths = runner.run()

    assert report_paths == [existing_report]
    assert _FakePipeline.launch_records == []


def test_close_pipeline_loggers_closes_pipeline_and_node_handlers(tmp_path: Path) -> None:
    pipeline_log = logging.getLogger("test_s3_runner_pipeline_logger")
    node_log = logging.getLogger("test_s3_runner_node_logger")
    pipeline_log.handlers.clear()
    node_log.handlers.clear()

    pipeline_handler = logging.FileHandler(tmp_path / "pipeline.log", mode="w")
    node_handler = logging.FileHandler(tmp_path / "node.log", mode="w")
    pipeline_log.addHandler(pipeline_handler)
    node_log.addHandler(node_handler)

    fake_node = type("FakeNode", (), {"node_logger": node_log})()
    fake_pipeline = type(
        "FakePipelineWithLoggers",
        (),
        {
            "logger": pipeline_log,
            "flow": type("FakeFlow", (), {"nodes": [fake_node]})(),
        },
    )()

    ta.S3TarZekeAnalysisRunner._close_pipeline_loggers(fake_pipeline)

    assert pipeline_log.handlers == []
    assert node_log.handlers == []
    assert pipeline_handler.stream is None
    assert node_handler.stream is None


def test_tar_apo_protein_rmsd_runner_stages_1_state_and_shared_reference(tmp_path: Path, monkeypatch) -> None:
    archive_path = tmp_path / "apo_system.tar"
    _make_apo_backup_archive(archive_path)
    reference_path = tmp_path / "targetref_shared.rst7"
    reference_path.write_text("reference", encoding="utf-8")
    _FakePipeline.launch_records.clear()

    monkeypatch.setattr(ta, "Pipeline", _FakePipeline)
    extraction_calls: list[tuple[Path, Path]] = []

    def _fake_extract_protein_only_inputs(
        self, *, topology_path: Path, trajectory_path: Path, inputs_dir: Path, protein_residue_mask: str
    ):
        extraction_calls.append((topology_path, trajectory_path))
        protein_topology = inputs_dir / "target_complex_trial.parm7"
        protein_trajectory = inputs_dir / "target_complex_trial_1.00000.nc"
        protein_topology.write_text("protein-parm7", encoding="utf-8")
        protein_trajectory.write_text("protein-nc", encoding="utf-8")
        return protein_topology, protein_trajectory

    def _fake_stage_reference_file(
        self,
        *,
        inputs_dir: Path,
        complex_topology_path: Path,
        protein_topology_path: Path,
        protein_residue_mask: str,
    ):
        staged_reference = inputs_dir / "targetref_shared.rst7"
        staged_reference.write_text("protein-ref", encoding="utf-8")
        return staged_reference

    def _fake_stage_startup_structure(
        self,
        *,
        inputs_dir: Path,
        protein_topology_path: Path,
        protein_trajectory_path: Path,
        reference_path: Path | None,
    ):
        startup_structure = inputs_dir / "target_complex_trial.rst7"
        startup_structure.write_text("protein-rst7", encoding="utf-8")
        return startup_structure

    monkeypatch.setattr(ta.TarApoProteinRMSDRunner, "_extract_protein_only_inputs", _fake_extract_protein_only_inputs)
    monkeypatch.setattr(ta.TarApoProteinRMSDRunner, "_stage_reference_file", _fake_stage_reference_file)
    monkeypatch.setattr(ta.TarApoProteinRMSDRunner, "_stage_startup_structure", _fake_stage_startup_structure)
    monkeypatch.setattr(ta.TarApoProteinRMSDRunner, "_get_protein_resids", staticmethod(lambda _: [10, 11, 12]))

    runner = ta.TarApoProteinRMSDRunner(
        archive_paths=[archive_path],
        output_root=tmp_path / "outputs",
        binding_site_rmsd_selection="protein and resid 10 11 12",
        reference_path=reference_path,
    )

    leaf_dirs = runner.run()

    assert leaf_dirs == [tmp_path / "outputs" / "apo_system" / "trial_1" / "leaf_apo_protein_rmsd_t1"]
    assert (leaf_dirs[0] / "protein-rmsd.dat").is_file()
    assert (leaf_dirs[0] / "binding-site-rmsd.dat").is_file()

    final_trial_dir = tmp_path / "outputs" / "apo_system" / "trial_1"
    assert not (final_trial_dir / "__inputs__").exists()
    assert not (final_trial_dir / "artifactmap.yaml").exists()
    assert not (tmp_path / "outputs" / "apo_system" / "__staging__").exists()
    assert not (tmp_path / "outputs" / "apo_system" / "__trial_stage__").exists()

    assert len(_FakePipeline.launch_records) == 1
    assert extraction_calls[0][0].name == "complex_trial.parm7"
    assert extraction_calls[0][1].name == "complex_trial_1.00000.nc"
    artifact_entries = _FakePipeline.launch_records[0]["artifact_map"]["artifacts"]
    assert artifact_entries[0]["class"] == "TargetProteinTopology"
    assert artifact_entries[1]["class"] == "ProteinTargetTrajectoryNC"
    assert artifact_entries[1]["file"].endswith("target_complex_trial_1.00000.nc")
    assert artifact_entries[2]["class"] == "TargetProteinRestart"
    assert artifact_entries[2]["file"].endswith("target_complex_trial.rst7")
    assert artifact_entries[3]["class"] == "TargetProteinReferenceRestart"
    assert artifact_entries[3]["file"].endswith("targetref_shared.rst7")


def test_tar_apo_protein_rmsd_runner_skips_existing_archive_directory(tmp_path: Path, monkeypatch) -> None:
    archive_path = tmp_path / "apo_existing.tar"
    _make_apo_backup_archive(archive_path)
    _FakePipeline.launch_records.clear()

    existing_leaf_dir = tmp_path / "outputs" / "apo_existing" / "trial_1" / "leaf_apo_protein_rmsd_t1"
    existing_leaf_dir.mkdir(parents=True, exist_ok=True)
    (existing_leaf_dir / "protein-rmsd.dat").write_text("# existing\n", encoding="utf-8")
    (existing_leaf_dir / "binding-site-rmsd.dat").write_text("# existing\n", encoding="utf-8")

    monkeypatch.setattr(ta, "Pipeline", _FakePipeline)

    runner = ta.TarApoProteinRMSDRunner(
        archive_paths=[archive_path],
        output_root=tmp_path / "outputs",
        binding_site_rmsd_selection="protein and resid 10 11 12",
    )

    leaf_dirs = runner.run()

    assert leaf_dirs == [existing_leaf_dir]
    assert _FakePipeline.launch_records == []


def test_s3_tar_apo_protein_rmsd_runner_stages_1_state_and_shared_reference(tmp_path: Path, monkeypatch) -> None:
    archive_path = tmp_path / "apo_system_s3.tar"
    _make_apo_backup_archive(archive_path)
    archive_url = "s3://bucket/results/apo_system_s3.tar"
    reference_path = tmp_path / "targetref_shared_s3.rst7"
    reference_path.write_text("reference", encoding="utf-8")

    fake_mover = _FakeS3Mover({archive_url: archive_path}, ["results/apo_system_s3.tar"])
    _FakePipeline.launch_records.clear()

    monkeypatch.setattr(ta, "S3URL", _FakeS3URL)
    monkeypatch.setattr(ta, "S3Mover", object())
    monkeypatch.setattr(ta, "Pipeline", _FakePipeline)
    extraction_calls: list[tuple[Path, Path]] = []

    def _fake_extract_protein_only_inputs(
        self, *, topology_path: Path, trajectory_path: Path, inputs_dir: Path, protein_residue_mask: str
    ):
        extraction_calls.append((topology_path, trajectory_path))
        protein_topology = inputs_dir / "target_complex_trial.parm7"
        protein_trajectory = inputs_dir / "target_complex_trial_1.00000.nc"
        protein_topology.write_text("protein-parm7", encoding="utf-8")
        protein_trajectory.write_text("protein-nc", encoding="utf-8")
        return protein_topology, protein_trajectory

    def _fake_stage_reference_file(
        self,
        *,
        inputs_dir: Path,
        complex_topology_path: Path,
        protein_topology_path: Path,
        protein_residue_mask: str,
    ):
        staged_reference = inputs_dir / "targetref_shared_s3.rst7"
        staged_reference.write_text("protein-ref", encoding="utf-8")
        return staged_reference

    def _fake_stage_startup_structure(
        self,
        *,
        inputs_dir: Path,
        protein_topology_path: Path,
        protein_trajectory_path: Path,
        reference_path: Path | None,
    ):
        startup_structure = inputs_dir / "target_complex_trial.rst7"
        startup_structure.write_text("protein-rst7", encoding="utf-8")
        return startup_structure

    monkeypatch.setattr(
        ta.S3TarApoProteinRMSDRunner,
        "_extract_protein_only_inputs",
        _fake_extract_protein_only_inputs,
    )
    monkeypatch.setattr(
        ta.S3TarApoProteinRMSDRunner,
        "_stage_reference_file",
        _fake_stage_reference_file,
    )
    monkeypatch.setattr(
        ta.S3TarApoProteinRMSDRunner,
        "_stage_startup_structure",
        _fake_stage_startup_structure,
    )
    monkeypatch.setattr(ta.S3TarApoProteinRMSDRunner, "_get_protein_resids", staticmethod(lambda _: [10, 11, 12]))

    runner = ta.S3TarApoProteinRMSDRunner(
        s3_url="s3://bucket/results",
        output_root=tmp_path / "outputs",
        binding_site_rmsd_selection="protein and resid 10 11 12",
        reference_path=reference_path,
        s3_mover=fake_mover,
    )

    leaf_dirs = runner.run()

    assert leaf_dirs == [tmp_path / "outputs" / "apo_system_s3" / "trial_1" / "leaf_apo_protein_rmsd_t1"]
    assert (leaf_dirs[0] / "protein-rmsd.dat").is_file()
    assert (leaf_dirs[0] / "binding-site-rmsd.dat").is_file()

    assert len(_FakePipeline.launch_records) == 1
    assert extraction_calls[0][0].name == "complex_trial.parm7"
    assert extraction_calls[0][1].name == "complex_trial_1.00000.nc"
    artifact_entries = _FakePipeline.launch_records[0]["artifact_map"]["artifacts"]
    assert artifact_entries[0]["class"] == "TargetProteinTopology"
    assert artifact_entries[1]["class"] == "ProteinTargetTrajectoryNC"
    assert artifact_entries[1]["file"].endswith("target_complex_trial_1.00000.nc")
    assert artifact_entries[2]["class"] == "TargetProteinRestart"
    assert artifact_entries[2]["file"].endswith("target_complex_trial.rst7")
    assert artifact_entries[3]["class"] == "TargetProteinReferenceRestart"
    assert artifact_entries[3]["file"].endswith("targetref_shared_s3.rst7")


def test_s3_tar_apo_protein_rmsd_runner_skips_existing_archive_directory(tmp_path: Path, monkeypatch) -> None:
    archive_path = tmp_path / "apo_existing_s3.tar"
    _make_apo_backup_archive(archive_path)
    archive_url = "s3://bucket/results/apo_existing_s3.tar"

    fake_mover = _FakeS3Mover({archive_url: archive_path}, ["results/apo_existing_s3.tar"])
    _FakePipeline.launch_records.clear()

    existing_leaf_dir = tmp_path / "outputs" / "apo_existing_s3" / "trial_1" / "leaf_apo_protein_rmsd_t1"
    existing_leaf_dir.mkdir(parents=True, exist_ok=True)
    (existing_leaf_dir / "protein-rmsd.dat").write_text("# existing\n", encoding="utf-8")
    (existing_leaf_dir / "binding-site-rmsd.dat").write_text("# existing\n", encoding="utf-8")

    monkeypatch.setattr(ta, "S3URL", _FakeS3URL)
    monkeypatch.setattr(ta, "S3Mover", object())
    monkeypatch.setattr(ta, "Pipeline", _FakePipeline)

    runner = ta.S3TarApoProteinRMSDRunner(
        s3_url="s3://bucket/results",
        output_root=tmp_path / "outputs",
        binding_site_rmsd_selection="protein and resid 10 11 12",
        s3_mover=fake_mover,
    )

    leaf_dirs = runner.run()

    assert leaf_dirs == [existing_leaf_dir]
    assert _FakePipeline.launch_records == []


def test_tar_apo_protein_rmsd_runner_builds_cpptraj_mask_ranges() -> None:
    assert ta.TarApoProteinRMSDRunner._resids_to_cpptraj_mask([10, 11, 12, 20, 22, 23]) == ":10-12,:20,:22-23"


def test_tar_apo_protein_rmsd_runner_resolves_reference_paths_to_absolute(tmp_path: Path, monkeypatch) -> None:
    reference_path = tmp_path / "targetref_shared.rst7"
    reference_topology_path = tmp_path / "reference_complex.parm7"
    reference_path.write_text("reference", encoding="utf-8")
    reference_topology_path.write_text("reference topology", encoding="utf-8")
    monkeypatch.chdir(tmp_path)

    runner = ta.TarApoProteinRMSDRunner(
        archive_paths=[],
        output_root=tmp_path / "outputs",
        binding_site_rmsd_selection="protein and resid 10 11 12",
        reference_path=Path("targetref_shared.rst7"),
        reference_topology_path=Path("reference_complex.parm7"),
    )

    assert runner.reference_path == reference_path.resolve()
    assert runner.reference_topology_path == reference_topology_path.resolve()


def test_tar_apo_protein_rmsd_runner_uses_reference_topology_for_reference_stripping(
    tmp_path: Path, monkeypatch
) -> None:
    reference_path = tmp_path / "targetref_shared.rst7"
    reference_topology_path = tmp_path / "reference_complex.parm7"
    protein_topology_path = tmp_path / "target_complex_trial.parm7"
    reference_path.write_text("reference", encoding="utf-8")
    reference_topology_path.write_text("reference topology", encoding="utf-8")
    protein_topology_path.write_text("protein topology", encoding="utf-8")

    runner = ta.TarApoProteinRMSDRunner(
        archive_paths=[],
        output_root=tmp_path / "outputs",
        binding_site_rmsd_selection="protein and resid 10 11 12",
        reference_path=reference_path,
        reference_topology_path=reference_topology_path,
    )

    monkeypatch.setattr(ta.TarApoProteinRMSDRunner, "_reference_matches_topology", staticmethod(lambda *_: False))

    calls: list[list[str]] = []

    def _fake_run(cmd, cwd, capture_output, text, check):
        calls.append(cmd)
        staged_reference = Path(cwd) / reference_path.name
        staged_reference.write_text("protein-only ref", encoding="utf-8")
        return type("Completed", (), {"returncode": 0, "stdout": "", "stderr": ""})()

    monkeypatch.setattr(ta.subprocess, "run", _fake_run)

    staged_reference = runner._stage_reference_file(
        inputs_dir=tmp_path,
        complex_topology_path=tmp_path / "trial_complex.parm7",
        protein_topology_path=protein_topology_path,
        protein_residue_mask=":10-12",
    )

    script_text = (tmp_path / "extract_protein_reference.cpptraj.in").read_text(encoding="utf-8")
    assert f"parm {reference_topology_path}" in script_text
    assert staged_reference == tmp_path / reference_path.name
    assert calls[0][0] == "cpptraj"


def test_tar_apo_protein_rmsd_runner_preserves_failed_staging(tmp_path: Path, monkeypatch) -> None:
    archive_path = tmp_path / "apo_failure.tar"
    _make_apo_backup_archive(archive_path)

    monkeypatch.setattr(ta, "Pipeline", _FakePipeline)

    def _fake_extract_protein_only_inputs(
        self, *, topology_path: Path, trajectory_path: Path, inputs_dir: Path, protein_residue_mask: str
    ):
        raise RuntimeError("boom")

    monkeypatch.setattr(ta.TarApoProteinRMSDRunner, "_extract_protein_only_inputs", _fake_extract_protein_only_inputs)
    monkeypatch.setattr(ta.TarApoProteinRMSDRunner, "_get_protein_resids", staticmethod(lambda _: [10, 11, 12]))

    runner = ta.TarApoProteinRMSDRunner(
        archive_paths=[archive_path],
        output_root=tmp_path / "outputs",
        binding_site_rmsd_selection="protein and resid 10 11 12",
    )

    with pytest.raises(RuntimeError, match="boom"):
        runner.run()

    archive_root = tmp_path / "outputs" / "apo_failure"
    assert (archive_root / "__staging__" / "apo_failure.tar").is_file()
    assert (archive_root / "__trial_stage__" / "trial_1" / "t1" / "__inputs__").is_dir()
