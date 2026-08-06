"""The analysis manifest: coverage, determinism, portability, and the clobber net.

The manifest is what lets anything outside a running pipeline -- a notebook, a
downstream report, an S3 prefix with no amberscope install -- read an analysis
work directory without guessing encodings from suffixes or column meanings from
headers.  These tests pin the four properties that make that true:

* it describes **every** file the node emitted, including artifacts nobody has
  declared a schema for;
* two sibling nodes writing into one directory leave two manifests
  (the ``WorkNodeDummy`` clobber regression);
* ``path`` is relative, so the directory survives being copied or uploaded;
* the bytes are identical across runs, so diffs mean something.
"""

from __future__ import annotations

import json
import logging
import shutil
from pathlib import Path

import pytest

from amberstudio.artifacts import ArtifactContainer
from amberstudio.artifacts.analysis import LigandRMSDDataFile, ProteinLigandHBondCSVFile
from amberstudio.artifacts.analysis.misc import PythonScript
from amberstudio.artifacts.baseartifact import ArtifactRegistry

from amberscope.analysis.manifest import (
    MANIFEST_VERSION,
    manifest_name,
    read_manifest,
    write_manifest,
)
from amberscope.artifacts.analysis import (
    ContactBarcodePlotPNG,
    ProteinLigandSaltBridgeCSVFile,
    ProteinLigandWaterBridgeCSVFile,
    ScopeAnalysisManifestJSON,
)

SYSNAME = "sysA"


def _write(path: Path, text: str = "x\n") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _work_dir(tmp_path: Path) -> Path:
    """Build a synthetic analysis work directory with one file per artifact kind."""
    work_dir = tmp_path / "work"
    work_dir.mkdir()
    _write(work_dir / f"protein-ligand-hbonds_{SYSNAME}.csv", "frame,time_ps\n0,0.0\n")
    _write(work_dir / f"ligand-rmsd_{SYSNAME}.dat", "0 0.0 1.0\n")
    _write(work_dir / f"contact-barcode_{SYSNAME}.png", "not-really-a-png\n")
    _write(work_dir / f"{SYSNAME}_script.py", "print('hi')\n")
    return work_dir


def _container(work_dir: Path) -> ArtifactContainer:
    """The output container a real analysis node would hand to the writer."""
    return ArtifactContainer(
        SYSNAME,
        [
            ProteinLigandHBondCSVFile(work_dir / f"protein-ligand-hbonds_{SYSNAME}.csv"),
            LigandRMSDDataFile(work_dir / f"ligand-rmsd_{SYSNAME}.dat"),
            ContactBarcodePlotPNG(work_dir / f"contact-barcode_{SYSNAME}.png"),
            # Deliberately undeclared in SCHEMAS: the manifest must still list it.
            PythonScript(work_dir / f"{SYSNAME}_script.py"),
        ],
    )


def _entries(document: dict) -> dict[str, dict]:
    return {entry["artifact"]: entry for entry in document["files"]}


# ---------------------------------------------------------------- naming


def test_manifest_name_embeds_system_and_node() -> None:
    assert manifest_name("sysA", "hbonds_t1") == "scope-manifest_sysA_hbonds_t1.json"


def test_written_filename_resolves_back_to_the_artifact_class(tmp_path: Path) -> None:
    """``(prefix, suffix)`` is untouched, so filename resolution still works.

    The disambiguating ``node_id`` lives in the *stem*, exactly as
    ``AnalysisHTMLReport``'s label does, so ``create_instance_by_filename``
    keeps resolving the name.
    """
    work_dir = _work_dir(tmp_path)
    path = write_manifest(work_dir, _container(work_dir), sysname=SYSNAME, node_id="hbonds_t1")
    instance = ArtifactRegistry.create_instance_by_filename(path)
    assert isinstance(instance, ScopeAnalysisManifestJSON)


# ---------------------------------------------------------------- coverage


def test_every_emitted_file_appears_in_the_manifest(tmp_path: Path) -> None:
    work_dir = _work_dir(tmp_path)
    path = write_manifest(work_dir, _container(work_dir), sysname=SYSNAME, node_id="hbonds_t1")
    document = read_manifest(path)

    listed = {entry["path"] for entry in document["files"]}
    on_disk = {p.name for p in work_dir.iterdir() if p != path}
    assert listed == on_disk


def test_manifest_header_records_system_and_worknode(tmp_path: Path) -> None:
    work_dir = _work_dir(tmp_path)
    path = write_manifest(work_dir, _container(work_dir), sysname=SYSNAME, node_id="hbonds_t1")
    document = read_manifest(path)
    assert document["amberscope_manifest"] == MANIFEST_VERSION
    assert document["sysname"] == SYSNAME
    assert document["worknode"] == "hbonds_t1"


def test_columns_and_metrics_come_from_schemas(tmp_path: Path) -> None:
    """Nothing here is hand-written per node; it is all derived from ``SCHEMAS``."""
    work_dir = _work_dir(tmp_path)
    path = write_manifest(work_dir, _container(work_dir), sysname=SYSNAME, node_id="hbonds_t1")
    entry = _entries(read_manifest(path))["ProteinLigandHBondCSVFile"]

    assert entry["prefix"] == "protein-ligand-hbonds"
    assert entry["dialect"] == "csv"
    assert entry["row_scope"] == "event"
    assert entry["content_type"] is None
    assert entry["metrics"] == [
        {
            "name": "protein-ligand-hbonds:count",
            "unit": "count",
            "label": "Hydrogen bonds",
            "per_frame": "count",
        }
    ]
    columns = {column["name"]: column for column in entry["columns"]}
    assert columns["time_ps"] == {"name": "time_ps", "unit": "ps", "label": "Time", "role": "axis"}
    assert columns["distance_angstrom"]["role"] == "detail"
    assert columns["acceptor_index"]["role"] == "identifier"


def test_dat_series_declares_the_whitespace_dialect(tmp_path: Path) -> None:
    work_dir = _work_dir(tmp_path)
    path = write_manifest(work_dir, _container(work_dir), sysname=SYSNAME, node_id="rmsd_t1")
    entry = _entries(read_manifest(path))["LigandRMSDDataFile"]
    assert entry["dialect"] == "dat"
    assert entry["row_scope"] == "frame"
    assert [metric["name"] for metric in entry["metrics"]] == ["ligand-rmsd"]


def test_opaque_artifacts_are_described_never_converted(tmp_path: Path) -> None:
    """Contract rule 9: a PNG gets a ``content_type`` and no columns or metrics."""
    work_dir = _work_dir(tmp_path)
    path = write_manifest(work_dir, _container(work_dir), sysname=SYSNAME, node_id="contacts_t1")
    entry = _entries(read_manifest(path))["ContactBarcodePlotPNG"]
    assert entry["dialect"] == "opaque"
    assert entry["row_scope"] == "opaque"
    assert entry["content_type"] == "image/png"
    assert entry["columns"] == []
    assert entry["metrics"] == []


def test_artifact_without_a_schema_is_listed_with_nulls_and_warns(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """Never omit a file that exists -- make the gap loud instead."""
    work_dir = _work_dir(tmp_path)
    with caplog.at_level(logging.WARNING, logger="amberscope.analysis.manifest"):
        path = write_manifest(work_dir, _container(work_dir), sysname=SYSNAME, node_id="watpocket_t1")

    entry = _entries(read_manifest(path))["PythonScript"]
    assert entry["dialect"] is None
    assert entry["row_scope"] is None
    assert entry["content_type"] is None
    assert entry["columns"] == []
    assert entry["metrics"] == []
    assert entry["prefix"] is None  # ``PythonScript.prefix`` is the empty string
    assert "PythonScript" in caplog.text


# ------------------------------------------------------------- round trip


def test_read_manifest_round_trips_write_manifest(tmp_path: Path) -> None:
    work_dir = _work_dir(tmp_path)
    path = write_manifest(work_dir, _container(work_dir), sysname=SYSNAME, node_id="hbonds_t1")
    assert read_manifest(path) == json.loads(path.read_text(encoding="utf-8"))


def test_read_manifest_rejects_an_unknown_version(tmp_path: Path) -> None:
    path = tmp_path / manifest_name(SYSNAME, "hbonds_t1")
    path.write_text(json.dumps({"amberscope_manifest": MANIFEST_VERSION + 1, "files": []}), encoding="utf-8")
    with pytest.raises(ValueError, match="understands only"):
        read_manifest(path)


def test_read_manifest_rejects_a_document_without_a_version(tmp_path: Path) -> None:
    path = tmp_path / manifest_name(SYSNAME, "hbonds_t1")
    path.write_text(json.dumps({"files": []}), encoding="utf-8")
    with pytest.raises(ValueError, match="amberscope_manifest"):
        read_manifest(path)


def test_read_manifest_rejects_a_non_object_document(tmp_path: Path) -> None:
    path = tmp_path / manifest_name(SYSNAME, "hbonds_t1")
    path.write_text(json.dumps([1, 2, 3]), encoding="utf-8")
    with pytest.raises(ValueError, match="not an amberscope manifest"):
        read_manifest(path)


# ------------------------------------------------- the WorkNodeDummy clobber


def test_two_sibling_nodes_leave_two_distinct_manifests(tmp_path: Path) -> None:
    """The whole reason ``node_id`` is in the filename.

    ``flow.leaf`` is a ``WorkNodeDummy``: it copies every input artifact into a
    single work directory.  With ``scope-manifest_<sysname>.json`` the ~8
    analysis nodes of one system would overwrite one another, leaving a run that
    looks like it produced one manifest when what survived was an arbitrary
    single node's.  This is the same failure ``analysis-report_<sys>.html`` hit.
    """
    work_dir = _work_dir(tmp_path)
    container = _container(work_dir)

    first = write_manifest(work_dir, container, sysname=SYSNAME, node_id="hbonds_t1")
    second = write_manifest(work_dir, container, sysname=SYSNAME, node_id="bridges_t1")

    assert first != second
    assert first.exists() and second.exists()
    assert sorted(p.name for p in work_dir.glob("scope-manifest_*.json")) == [
        f"scope-manifest_{SYSNAME}_bridges_t1.json",
        f"scope-manifest_{SYSNAME}_hbonds_t1.json",
    ]
    assert read_manifest(first)["worknode"] == "hbonds_t1"
    assert read_manifest(second)["worknode"] == "bridges_t1"


def test_a_manifest_never_describes_another_manifest(tmp_path: Path) -> None:
    """A re-run finds its own previous manifest on disk; it must not list itself."""
    work_dir = _work_dir(tmp_path)
    container = _container(work_dir)
    write_manifest(work_dir, container, sysname=SYSNAME, node_id="hbonds_t1")
    path = write_manifest(work_dir, container, sysname=SYSNAME, node_id="hbonds_t1")
    assert "ScopeAnalysisManifestJSON" not in _entries(read_manifest(path))


# ------------------------------------------------- portability + determinism


def test_paths_are_relative_and_survive_a_directory_move(tmp_path: Path) -> None:
    work_dir = _work_dir(tmp_path)
    path = write_manifest(work_dir, _container(work_dir), sysname=SYSNAME, node_id="hbonds_t1")

    document = read_manifest(path)
    for entry in document["files"]:
        assert not Path(entry["path"]).is_absolute()
        assert not entry["path"].startswith("..")

    elsewhere = tmp_path / "uploaded" / "somewhere-else"
    shutil.copytree(work_dir, elsewhere)
    moved = elsewhere / path.name
    for entry in read_manifest(moved)["files"]:
        assert (moved.parent / entry["path"]).is_file()


def test_files_are_sorted_by_path(tmp_path: Path) -> None:
    work_dir = _work_dir(tmp_path)
    path = write_manifest(work_dir, _container(work_dir), sysname=SYSNAME, node_id="hbonds_t1")
    paths = [entry["path"] for entry in read_manifest(path)["files"]]
    assert paths == sorted(paths)


def test_two_runs_produce_byte_identical_manifests(tmp_path: Path) -> None:
    """Determinism is an amberscope invariant: a reordering manifest kills diffs."""
    work_dir = _work_dir(tmp_path)
    container = _container(work_dir)

    first = write_manifest(work_dir, container, sysname=SYSNAME, node_id="hbonds_t1").read_bytes()
    second = write_manifest(work_dir, _container(work_dir), sysname=SYSNAME, node_id="hbonds_t1").read_bytes()
    assert first == second


def test_sibling_analysis_nodes_do_not_collide_at_a_fan_in_consumer(tmp_path: Path) -> None:
    """The manifest must never become a graph-propagating artifact.

    Regression for the runtime failure that making it one caused::

        RuntimeError: Node scope_report_t1_complex_abfeproduction_first has
        ancestors which output the same artifacts.
        Common artifacts: ['ScopeAnalysisManifestJSON[default]'].

    ``AnalysisHTMLReport`` is a fan-in over every analysis node of a system, and
    ``BaseScheduler.get_output_from_ancestors`` refuses to merge two ancestors
    that output the same artifact type unless the consumer sets
    ``takes_multiple_artifacts``/``takes_multiple_nodes``.  Every analysis node
    emits a manifest, so declaring it an output made *every* injected report
    unschedulable -- the run died before the report started.

    The guard already exempts ``RunConfigFile`` for exactly this reason, but that
    exemption is a hardcoded amberstudio name and teaching the platform about an
    amberscope class would be the wrong direction for a downstream package.  So
    the manifest stays off the graph: it is written beside the outputs and
    collected from disk by ``ScopeS3AnalysisBackup._sibling_manifests``.

    This asserts the guard's own condition -- an empty intersection of bound
    keys -- against two real sibling nodes, because the per-node manifest tests
    all passed while the pipeline was broken.
    """
    from amberstudio.artifacts.binding import bind

    from amberscope.worknodes.analysis.bridges import (
        ProteinLigandSaltBridgeAnalysis,
        ProteinLigandWaterBridgeAnalysis,
    )

    containers = []
    for wnid, node_type, artifact_type in (
        ("scope_salt_bridges_t1_first", ProteinLigandSaltBridgeAnalysis, ProteinLigandSaltBridgeCSVFile),
        ("scope_water_bridges_t1_first", ProteinLigandWaterBridgeAnalysis, ProteinLigandWaterBridgeCSVFile),
    ):
        work_dir = tmp_path / wnid
        work_dir.mkdir()
        out_csv = work_dir / f"{artifact_type.prefix}{artifact_type.suffix}"
        out_csv.write_text("frame,time_ps\n0,0.000000\n", encoding="utf-8")
        node = node_type(wnid, logger=False)
        node.work_dir = work_dir
        containers.append(node.fill_output_artifacts("sys", out_csv=out_csv))
        # The manifest is on disk even though it is not in the container.
        assert (work_dir / manifest_name("sys", wnid)).is_file()

    common = bind(containers[0]).bound_keys().intersection(bind(containers[1]).bound_keys())
    assert common == set(), (
        f"Sibling analysis nodes share output artifact(s) {sorted(str(c) for c in common)}; "
        "a fan-in consumer such as AnalysisHTMLReport cannot be scheduled."
    )
