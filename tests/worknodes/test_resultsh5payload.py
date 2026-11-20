"""``ScopeResultsH5Payload`` (tiers, consolidation, robustness, size) and the archive reader.

The archive half goes through ``ResultsH5Archive``'s own attachment seams (``_build_attachments`` and
``_write_attachments``) on a bare netCDF4 file: the attachment group is what is under test, and a
full archive would need an edgembar edge on disk for nothing.
"""

from __future__ import annotations

import csv
import io
import json
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pytest

netCDF4 = pytest.importorskip("netCDF4")

from amberstudio.artifacts import ArtifactContainer, ResultsH5Attachment  # noqa: E402
from amberstudio.worknodes import ResultsH5Archive  # noqa: E402

from amberscope.analysis import SCHEMAS, discover, extract_results_h5, read_results_h5, results_h5_attrs  # noqa: E402
from amberscope.analysis.schema import ROW_SCOPE_EVENT, ROW_SCOPE_FRAME, ROW_SCOPE_OPAQUE  # noqa: E402
from amberstudio.artifacts import (  # noqa: E402
    BindingSiteRMSDDataFile,
    BindingSiteRMSFCSVFile,
    ProteinLigandHBondCSVFile,
    LigandRMSDBlockSummaryCSVFile,
    LigandRMSDDataFile,
    ProteinRMSDBlockSummaryCSVFile,
)

from amberscope.artifacts.analysis import (  # noqa: E402
    AnalysisReportHTML,
    ContactBarcodePlotPNG,
    LigandRotatableBondDihedralDiagramsCSVFile,
    LigandRotatableBondDihedralsCSVFile,
    ProLIFContactsCSVFile,
    ProLIFLigNetworkHTML,
    ScopeAnalysisManifestJSON,
    ScopeREMDiffusionCSV,
    ScopeREMExchangeAcceptanceCSV,
    ScopeREMOccupancyCSV,
    ScopeREMSummaryJSON,
    ScopeREMWalkerDriftCSV,
    ScopeREMWalkerTrajectoryCSV,
    ScopeTrialStatsCSV,
)
from amberscope.worknodes import ScopeResultsH5Payload  # noqa: E402
from amberscope.worknodes.resultsh5payload import RESULTS_H5_NAMESPACE, results_h5_tier  # noqa: E402

_SYS = "sys1"
_BLOCK_HEADER = "metric,block_index,block_start_frame,block_end_frame,block_n_samples,n_blocks,mean,std\n"


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _payload(tmp_path: Path, inputs: dict[str, list[Any]], tier: str = "summary") -> ScopeResultsH5Payload:
    """``tier`` defaults to ``"summary"`` here to keep the fixtures small; the node's own default is tested below."""
    node = ScopeResultsH5Payload("scope_results_h5_resultsh5_abfe", tier=tier, attrs={"states": ["last"]}, logger=False)
    node.work_dir = tmp_path / "payload"
    node.work_dir.mkdir(parents=True, exist_ok=True)
    node.input_artifacts = {node_id: ArtifactContainer(node_id, arts) for node_id, arts in inputs.items()}
    return node


def _index(node: ScopeResultsH5Payload, tmp_path: Path) -> dict[str, Any]:
    (artifact,) = list(node._run(cwd=tmp_path, sysname=_SYS))
    assert isinstance(artifact, ResultsH5Attachment)
    return json.loads(Path(artifact.filepath).read_text(encoding="utf-8"))


def _embed(node: ScopeResultsH5Payload, tmp_path: Path, archive_path: Path) -> Path:
    """Run the payload, then write its attachment into ``archive_path`` the way the archive does."""
    output = node._run(cwd=tmp_path, sysname=_SYS)
    archive = ResultsH5Archive("resultsh5_abfe", logger=False)
    archive.input_artifacts = {node.id: output}
    payloads = archive._build_attachments(_SYS)
    with netCDF4.Dataset(archive_path, "w", format="NETCDF4") as dataset:
        archive._write_attachments(dataset, payloads)
    return archive_path


def _two_trial_inputs(tmp_path: Path) -> dict[str, list[Any]]:
    """Two trials' worth of outputs across every tier, each in its own node directory."""
    inputs: dict[str, list[Any]] = {}
    for trial in (1, 2):
        node_id = f"scope_ligand_rmsd_block_summary_t{trial}_complex_abfe_last"
        d = tmp_path / node_id
        block = _write(
            d / f"{LigandRMSDBlockSummaryCSVFile.prefix}_t{trial}.csv",
            _BLOCK_HEADER + f"ligand-rmsd,0,0,49,50,2,{trial}.1,0.2\nligand-rmsd,1,50,99,50,2,{trial}.3,0.1\n",
        )
        dat = _write(d / f"{LigandRMSDDataFile.prefix}_t{trial}.dat", "0 0.0 1.0\n1 2.0 1.1\n")
        html = _write(d / f"{AnalysisReportHTML.prefix}_t{trial}.html", "<html></html>")
        _write(
            d / f"{ScopeAnalysisManifestJSON.prefix}_t{trial}.json",
            json.dumps({"manifest_version": 1, "outputs": [{"path": block.name}]}),
        )
        inputs[node_id] = [
            LigandRMSDBlockSummaryCSVFile(block),
            LigandRMSDDataFile(dat),
            AnalysisReportHTML(html),
        ]
    stats = _write(
        tmp_path / "collect" / f"{ScopeTrialStatsCSV.prefix}_abfe.csv",
        "env,trial,stage,lambda,metric,n,mean\ncomplex,1,prod,last,ligand-rmsd,100,1.2\n",
    )
    rem = _write(tmp_path / "rem" / f"{ScopeREMSummaryJSON.prefix}_t1.json", json.dumps({"round_trips": 3}))
    inputs["scope_trial_collect"] = [ScopeTrialStatsCSV(stats)]
    inputs["scope_rem_summary_t1_complex_abfe"] = [ScopeREMSummaryJSON(rem)]
    return inputs


# ------------------------------------------------------------------ tiers


@pytest.mark.parametrize("cls", list(SCHEMAS), ids=lambda c: c.__name__)
def test_every_described_output_has_a_tier_decision(cls: type) -> None:
    """The contract decides the tier: frame and event rows are trajectory-tier, never summary."""
    schema = SCHEMAS[cls]
    tier = results_h5_tier(cls)
    assert tier in (None, "summary", "trajectory")
    if schema.row_scope in (ROW_SCOPE_FRAME, ROW_SCOPE_EVENT):
        assert tier == "trajectory"
    if schema.row_scope == ROW_SCOPE_OPAQUE and cls not in (
        ScopeREMSummaryJSON,
        ScopeAnalysisManifestJSON,
        ProLIFLigNetworkHTML,
    ):
        assert tier is None


@pytest.mark.parametrize(
    ("cls", "expected"),
    [
        (ScopeTrialStatsCSV, "summary"),
        (BindingSiteRMSFCSVFile, "summary"),
        (ScopeREMSummaryJSON, "summary"),
        (ScopeAnalysisManifestJSON, "summary"),
        (ScopeREMWalkerDriftCSV, "trajectory"),
        (ScopeREMOccupancyCSV, "trajectory"),
        (ScopeREMExchangeAcceptanceCSV, "trajectory"),
        (LigandRotatableBondDihedralDiagramsCSVFile, "trajectory"),
        (LigandRotatableBondDihedralsCSVFile, "trajectory"),
        (ProLIFContactsCSVFile, "trajectory"),
        (ProLIFLigNetworkHTML, "trajectory"),
        (ScopeREMDiffusionCSV, None),
        (ScopeREMWalkerTrajectoryCSV, None),
        (ContactBarcodePlotPNG, None),
        (AnalysisReportHTML, None),
    ],
)
def test_the_tier_overrides(cls: type, expected: Any) -> None:
    assert results_h5_tier(cls) == expected


def test_the_default_tier_is_trajectory() -> None:
    assert ScopeResultsH5Payload("p", logger=False).tier == "trajectory"


def test_unknown_tier_is_refused() -> None:
    with pytest.raises(ValueError, match="tier"):
        ScopeResultsH5Payload("p", tier="all", logger=False)


# ------------------------------------------------------------ consolidation


def test_summary_consolidates_by_class_and_leaves_the_rest_out(tmp_path: Path) -> None:
    index = _index(_payload(tmp_path, _two_trial_inputs(tmp_path)), tmp_path)
    assert index["namespace"] == RESULTS_H5_NAMESPACE
    names = [m["name"] for m in index["members"]]
    assert names == sorted(set(names), key=names.index)  # no duplicates
    assert set(names) == {
        LigandRMSDBlockSummaryCSVFile.prefix,
        ScopeTrialStatsCSV.prefix,
        ScopeREMSummaryJSON.prefix,
        "scope-manifest",
    }
    attrs = index["attrs"]
    assert attrs["tier"] == "summary" and attrs["sysname"] == _SYS and attrs["states"] == ["last"]
    assert attrs["n_left_out"] == 4  # two .dat, two .html

    block = next(m for m in index["members"] if m["name"] == LigandRMSDBlockSummaryCSVFile.prefix)
    rows = list(csv.reader(io.StringIO(block["content"])))
    assert rows[0][:3] == ["source_node", "source_file", "metric"]
    assert len(rows) == 1 + 4
    assert {r[0] for r in rows[1:]} == {
        "scope_ligand_rmsd_block_summary_t1_complex_abfe_last",
        "scope_ligand_rmsd_block_summary_t2_complex_abfe_last",
    }
    manifests = json.loads(next(m for m in index["members"] if m["name"] == "scope-manifest")["content"])
    assert len(manifests) == 2 and all(r["content"]["manifest_version"] == 1 for r in manifests)


def test_trajectory_adds_the_frame_series(tmp_path: Path) -> None:
    index = _index(_payload(tmp_path, _two_trial_inputs(tmp_path), tier="trajectory"), tmp_path)
    names = {m["name"] for m in index["members"]}
    assert LigandRMSDDataFile.prefix in names
    assert index["attrs"]["n_left_out"] == 2  # the .html


def test_a_class_with_two_headers_splits_into_two_members(tmp_path: Path) -> None:
    a = _write(tmp_path / "a" / f"{ProteinRMSDBlockSummaryCSVFile.prefix}_a.csv", _BLOCK_HEADER + "x,0,0,1,2,1,1,0\n")
    b = _write(tmp_path / "b" / f"{ProteinRMSDBlockSummaryCSVFile.prefix}_b.csv", "metric,mean\nx,1\n")
    index = _index(
        _payload(tmp_path, {"a": [ProteinRMSDBlockSummaryCSVFile(a)], "b": [ProteinRMSDBlockSummaryCSVFile(b)]}),
        tmp_path,
    )
    prefix = ProteinRMSDBlockSummaryCSVFile.prefix
    assert sorted(m["name"] for m in index["members"]) == [prefix, f"{prefix}.2"]


def test_no_inputs_and_missing_files_still_emit_an_empty_index(tmp_path: Path) -> None:
    """A failed predecessor is absent from the inputs; a vanished file is skipped. Neither raises."""
    gone = LigandRMSDBlockSummaryCSVFile(_write(tmp_path / f"{LigandRMSDBlockSummaryCSVFile.prefix}_x.csv", "a\n"))
    (tmp_path / f"{LigandRMSDBlockSummaryCSVFile.prefix}_x.csv").unlink()
    for inputs in ({}, {"failed": [gone]}):
        index = _index(_payload(tmp_path, inputs), tmp_path)
        assert index["members"] == []
        assert index["attrs"]["n_source_files"] == 0


def test_the_output_is_byte_deterministic(tmp_path: Path) -> None:
    inputs = _two_trial_inputs(tmp_path)
    first = Path(next(iter(_payload(tmp_path, inputs)._run(cwd=tmp_path, sysname=_SYS))).filepath).read_bytes()
    second = Path(next(iter(_payload(tmp_path, inputs)._run(cwd=tmp_path, sysname=_SYS))).filepath).read_bytes()
    assert first == second


def test_fill_output_artifacts_re_emits_the_index(tmp_path: Path) -> None:
    node = _payload(tmp_path, _two_trial_inputs(tmp_path))
    (made,) = list(node._run(cwd=tmp_path, sysname=_SYS))
    (filled,) = list(node.fill_output_artifacts(_SYS))
    assert Path(filled.filepath) == Path(made.filepath)
    with pytest.raises(FileNotFoundError):
        node.fill_output_artifacts("other")


# ------------------------------------------------------------- archive


def test_read_results_h5_round_trips_through_the_archive(tmp_path: Path) -> None:
    archive = _embed(_payload(tmp_path, _two_trial_inputs(tmp_path)), tmp_path, tmp_path / "edge.h5")
    tables = read_results_h5(archive)
    block = tables[LigandRMSDBlockSummaryCSVFile.prefix]
    assert isinstance(block, pd.DataFrame)
    assert list(block.columns[:2]) == ["source_node", "source_file"]
    assert len(block) == 4
    assert tables[ScopeREMSummaryJSON.prefix][0]["content"] == {"round_trips": 3}
    attrs = results_h5_attrs(archive)
    assert attrs["tier"] == "summary"
    assert attrs["states"] == ["last"]
    assert attrs["omitted"] == ""


def test_extract_results_h5_restores_files_discover_can_read(tmp_path: Path) -> None:
    inputs = _two_trial_inputs(tmp_path)
    archive = _embed(_payload(tmp_path, inputs), tmp_path, tmp_path / "edge.h5")
    out = extract_results_h5(archive, tmp_path / "restored")

    node_id = "scope_ligand_rmsd_block_summary_t1_complex_abfe_last"
    original = (tmp_path / node_id / f"{LigandRMSDBlockSummaryCSVFile.prefix}_t1.csv").read_text()
    restored = (out / node_id / f"{LigandRMSDBlockSummaryCSVFile.prefix}_t1.csv").read_text()
    assert restored == original
    found = {ref.artifact_type for ref in discover(out)}
    assert {LigandRMSDBlockSummaryCSVFile, ScopeTrialStatsCSV} <= found


def test_reading_an_archive_without_the_group_raises(tmp_path: Path) -> None:
    path = tmp_path / "bare.h5"
    with netCDF4.Dataset(path, "w", format="NETCDF4"):
        pass
    with pytest.raises(KeyError, match="attachments"):
        read_results_h5(path)


def test_extract_refuses_a_path_escape(tmp_path: Path) -> None:
    bad = _write(tmp_path / "evil" / f"{ScopeTrialStatsCSV.prefix}_x.csv", "env,mean\na,1\n")
    node = _payload(tmp_path, {"..": [ScopeTrialStatsCSV(bad)]})
    archive = _embed(node, tmp_path, tmp_path / "edge.h5")
    with pytest.raises(ValueError, match="unsafe"):
        extract_results_h5(archive, tmp_path / "restored")


# ---------------------------------------------------------------- size


def _block_csv(rng: np.random.Generator, metric: str, n_blocks: int = 5) -> str:
    rows = [_BLOCK_HEADER.rstrip("\n")]
    for b in range(n_blocks):
        rows.append(
            f"{metric},{b},{b * 200},{b * 200 + 199},200,{n_blocks},{rng.normal(2, 0.5):.6f},{rng.random():.6f}"
        )
    return "\n".join(rows) + "\n"


def test_a_three_trial_abfe_summary_stays_small(tmp_path: Path) -> None:
    """2 legs x 3 trials x 2 states with every summary-tier family: well under 256 KB in the archive."""
    rng = np.random.default_rng(7)
    inputs: dict[str, list[Any]] = {}
    for leg in ("complex", "binder"):
        for trial in (1, 2, 3):
            for state in ("first", "last"):
                suffix = f"t{trial}_{leg}_abfe_{state}"
                d = tmp_path / suffix
                arts: list[Any] = [
                    LigandRMSDBlockSummaryCSVFile(
                        _write(
                            d / f"{LigandRMSDBlockSummaryCSVFile.prefix}_{suffix}.csv", _block_csv(rng, "ligand-rmsd")
                        )
                    )
                ]
                if leg == "complex":
                    arts.append(
                        ProteinRMSDBlockSummaryCSVFile(
                            _write(
                                d / f"{ProteinRMSDBlockSummaryCSVFile.prefix}_{suffix}.csv",
                                _block_csv(rng, "protein-rmsd"),
                            )
                        )
                    )
                    rmsf = ["segid,resid,resname,atom_name,atom_index,n_atoms,rmsf_angstrom"]
                    rmsf += [f"A,{r},ALA,CA,{r * 10},1,{rng.random():.6f}" for r in range(40)]
                    arts.append(
                        BindingSiteRMSFCSVFile(
                            _write(d / f"{BindingSiteRMSFCSVFile.prefix}_{suffix}.csv", "\n".join(rmsf) + "\n")
                        )
                    )
                _write(d / f"{ScopeAnalysisManifestJSON.prefix}_{suffix}.json", json.dumps({"outputs": ["x"] * 5}))
                inputs[f"scope_{suffix}"] = arts
    stats = ["env,trial,stage,lambda,metric,n,mean,std,min,max"]
    stats += [
        f"complex,{t},prod,{s},m{m},1000,{rng.random():.6f},{rng.random():.6f},{rng.random():.6f},{rng.random():.6f}"
        for t in (1, 2, 3)
        for s in ("first", "last")
        for m in range(8)
    ]
    inputs["scope_trial_collect"] = [
        ScopeTrialStatsCSV(_write(tmp_path / "c" / f"{ScopeTrialStatsCSV.prefix}_abfe.csv", "\n".join(stats) + "\n"))
    ]

    archive = _embed(_payload(tmp_path, inputs), tmp_path, tmp_path / "edge.h5")
    assert archive.stat().st_size < 256 * 1024
    assert len(read_results_h5(archive)) <= 8


# ------------------------------------------------------ duplicates, groups


def test_identical_files_are_stored_once_and_restored_everywhere(tmp_path: Path) -> None:
    """Every chain over one molecule writes the same torsion depictions: keep one copy."""
    svg = 'bond_index,bond_label,torsion_label,svg\n0,C1-C2,C23-C1-C2-C3,"<svg>x</svg>"\n'
    prefix = LigandRotatableBondDihedralDiagramsCSVFile.prefix
    inputs = {
        node: [LigandRotatableBondDihedralDiagramsCSVFile(_write(tmp_path / node / f"{prefix}.csv", svg))]
        for node in ("scope_dihedrals_t1_complex_abfe_first", "scope_dihedrals_t1_complex_abfe_last")
    }
    node = _payload(tmp_path, inputs, tier="trajectory")
    index = _index(node, tmp_path)
    (diagrams,) = [m for m in index["members"] if m["name"] == prefix]
    assert diagrams["content"].count("<svg>") == 1
    (duplicates,) = [json.loads(m["content"]) for m in index["members"] if m["name"] == "scope-duplicates"]
    assert duplicates == [
        {
            "source_node": "scope_dihedrals_t1_complex_abfe_last",
            "source_file": f"{prefix}.csv",
            "same_as_node": "scope_dihedrals_t1_complex_abfe_first",
            "same_as_file": f"{prefix}.csv",
        }
    ]

    out = extract_results_h5(_embed(node, tmp_path, tmp_path / "edge.h5"), tmp_path / "restored")
    for node_id in inputs:  # same rows; the CSV writer re-quotes minimally
        restored = list(csv.reader(io.StringIO((out / node_id / f"{prefix}.csv").read_text())))
        assert restored == list(csv.reader(io.StringIO(svg)))


def test_event_tables_share_a_group_with_their_frame_axis(tmp_path: Path) -> None:
    d = tmp_path / "scope_hbonds_t1_complex_abfe_last"
    hb = _write(d / f"{ProteinLigandHBondCSVFile.prefix}.csv", "frame,time_ps,distance_angstrom\n3,6.0,2.9\n")
    axis = _write(d / f"{BindingSiteRMSDDataFile.prefix}.dat", "0 0.0 1.0\n1 2.0 1.1\n")
    other = _write(d / f"{LigandRMSDDataFile.prefix}.dat", "0 0.0 3.0\n1 2.0 3.1\n")
    node = _payload(
        tmp_path,
        {d.name: [ProteinLigandHBondCSVFile(hb), BindingSiteRMSDDataFile(axis), LigandRMSDDataFile(other)]},
        tier="trajectory",
    )
    groups = {m["name"]: m.get("group") for m in _index(node, tmp_path)["members"]}
    assert groups[ProteinLigandHBondCSVFile.prefix] == "frame-axis"
    assert groups[BindingSiteRMSDDataFile.prefix] == "frame-axis"
    assert groups[LigandRMSDDataFile.prefix] is None


def test_the_barcode_png_is_not_embedded_but_its_table_is(tmp_path: Path) -> None:
    d = tmp_path / "scope_contacts_t1_complex_abfe_last"
    png = d / f"{ContactBarcodePlotPNG.prefix}.png"
    png.parent.mkdir(parents=True)
    png.write_bytes(b"\x89PNG\r\n\x1a\n")
    table = _write(d / f"{ProLIFContactsCSVFile.prefix}.csv", "ligand,protein\nLIG1,ASP42\n")
    net = _write(d / f"{ProLIFLigNetworkHTML.prefix}.html", "<html>network</html>")
    node = _payload(
        tmp_path,
        {d.name: [ContactBarcodePlotPNG(png), ProLIFContactsCSVFile(table), ProLIFLigNetworkHTML(net)]},
        tier="trajectory",
    )
    names = {m["name"] for m in _index(node, tmp_path)["members"]}
    assert {ProLIFContactsCSVFile.prefix, ProLIFLigNetworkHTML.prefix} <= names
    assert ContactBarcodePlotPNG.prefix not in names
