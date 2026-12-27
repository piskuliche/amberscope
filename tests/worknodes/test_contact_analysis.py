"""Unit tests for the amberscope contact / bridge / dihedral / report worknodes.

Migrated verbatim out of ``amberstudio/tests/worknodes/test_contact_analysis.py``
when these worknodes moved to amberscope. The RMSD, RMSF, and hydrogen-bond
tests stayed behind with their worknodes.
"""

import re
from importlib import import_module
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from tests._workspace_harness import require_matplotlib, require_plotly, require_prolif

from amberstudio.primitives import ResourceRequest
from amberstudio.artifacts import (
    ArtifactContainer,
    BinderLigandTopology,
    BinderLigandTrajectoryNC,
)
from amberstudio.artifacts.analysis import (
    BindingSiteRMSDBlockSummaryCSVFile,
    BindingSiteRMSDDataFile,
    BindingSiteRMSFCSVFile,
    LigandRMSDDataFile,
    ProteinLigandHBondCSVFile,
    ProteinRMSDDataFile,
)

from amberscope.artifacts.analysis import (
    ContactBarcodePlotPNG,
    ContactFrequencyBlockSummaryCSVFile,
    ContactFrequencySummaryCSVFile,
    LigandRotatableBondDihedralDiagramsCSVFile,
    LigandRotatableBondDihedralsCSVFile,
    ProLIFContactsCSVFile,
    ProLIFLigNetworkHTML,
    ProteinLigandSaltBridgeCSVFile,
    ProteinLigandWaterBridgeCSVFile,
    WatpocketCSVFile,
)
from amberscope.worknodes.analysis import (
    AnalysisHTMLReport,
    ContactBarcodePlot,
    ContactFrequencySummary,
    LigandRotatableBondDihedrals,
    ProteinLigandContacts,
    ProteinLigandSaltBridgeAnalysis,
    ProteinLigandWaterBridgeAnalysis,
)
from amberscope.analysis import densify_counts, manifest_name, read_manifest
from amberscope.worknodes.analysis import bridges as bridges_analysis
from amberscope.worknodes.analysis import prolifcontacts as prolif_contacts_analysis
from amberscope.worknodes.analysis import dihedrals as dihedrals_analysis
from amberscope.worknodes.analysis import report as report_analysis


class _FakeAtomGroup:
    def __init__(self, size: int, indices=None) -> None:
        self._size = size
        self.indices = np.arange(size, dtype=int) if indices is None else np.array(indices, dtype=int)

    def __len__(self) -> int:
        return self._size


class _FakeAtom:
    def __init__(
        self,
        *,
        segid: str,
        resid: int,
        resname: str,
        name: str,
        index: int,
        element: str | None = None,
        bonded_atoms: list["_FakeAtom"] | None = None,
    ) -> None:
        self.segid = segid
        self.resid = resid
        self.resname = resname
        self.name = name
        self.index = index
        self.element = element
        self.bonded_atoms = bonded_atoms or []
        self.position = np.zeros(3, dtype=float)


class _FakeSelectedAtomGroup(_FakeAtomGroup):
    def __init__(self, atoms: list[_FakeAtom]) -> None:
        super().__init__(len(atoms), indices=[atom.index for atom in atoms])
        self.atoms = atoms

    def __getitem__(self, item):
        return self.atoms[item]

    def __iter__(self):
        return iter(self.atoms)


class _FakeUniverse:
    def __init__(self, top_path: Path, traj_path: Path) -> None:
        self.top_path = Path(top_path)
        self.traj_path = Path(traj_path)
        self.trajectory = [object(), object(), object()]

    def select_atoms(self, selection: str) -> _FakeAtomGroup:
        if selection in {"resname BAD", "name BAD"}:
            return _FakeAtomGroup(0)
        if selection.startswith("index "):
            indices = [int(value) for value in selection.split()[1:]]
            return _FakeAtomGroup(len(indices), indices=indices)
        return _FakeAtomGroup(5)


class _FakeRotatableTrajectory:
    def __init__(self, atom_group) -> None:
        self.atom_group = atom_group
        self.frames = [
            SimpleNamespace(frame=0, time=0.0),
            SimpleNamespace(frame=1, time=2.0),
        ]

    def __getitem__(self, item):
        if isinstance(item, slice):
            frames = self.frames[item]
            atom_group = self.atom_group

            class _Slice:
                def __iter__(self_nonlocal):
                    for frame_index, frame in enumerate(frames):
                        atom_group.frame_index = frame_index
                        yield frame

            return _Slice()
        return self.frames[item]


class _FakeRotatableAtomGroup(_FakeSelectedAtomGroup):
    def __init__(self, atoms: list[_FakeAtom], positions_by_frame: list[np.ndarray]) -> None:
        super().__init__(atoms)
        self.positions_by_frame = positions_by_frame
        self.frame_index = 0

    @property
    def positions(self) -> np.ndarray:
        return self.positions_by_frame[self.frame_index]


class _FakeRotatableUniverse:
    def __init__(self, top_path: Path, traj_path: Path) -> None:
        self.top_path = Path(top_path)
        self.traj_path = Path(traj_path)
        atoms = [
            _FakeAtom(segid="L", resid=1, resname="LIG", name="C1", index=0),
            _FakeAtom(segid="L", resid=1, resname="LIG", name="C2", index=1),
            _FakeAtom(segid="L", resid=1, resname="LIG", name="C3", index=2),
            _FakeAtom(segid="L", resid=1, resname="LIG", name="C4", index=3),
        ]
        positions_by_frame = [
            np.array(
                [
                    [1.0, 0.0, 0.0],
                    [0.0, 0.0, 0.0],
                    [0.0, 1.0, 0.0],
                    [1.0, 1.0, 1.0],
                ]
            ),
            np.array(
                [
                    [1.0, 0.0, 0.0],
                    [0.0, 0.0, 0.0],
                    [0.0, 1.0, 0.0],
                    [1.0, 1.0, -1.0],
                ]
            ),
        ]
        self.ligand_atoms = _FakeRotatableAtomGroup(atoms, positions_by_frame)
        self.trajectory = _FakeRotatableTrajectory(self.ligand_atoms)

    def select_atoms(self, selection: str):
        if selection == "resname BAD":
            return _FakeAtomGroup(0)
        return self.ligand_atoms


class _FakeRDKitBond:
    def __init__(self, begin_idx: int, end_idx: int, *, in_ring: bool = False) -> None:
        self._begin_idx = begin_idx
        self._end_idx = end_idx
        self._in_ring = in_ring

    def IsInRing(self) -> bool:
        return self._in_ring

    def GetBeginAtomIdx(self) -> int:
        return self._begin_idx

    def GetEndAtomIdx(self) -> int:
        return self._end_idx


class _FakeRDKitAtom:
    def __init__(self, idx: int, atomic_num: int = 6) -> None:
        self._idx = idx
        self._atomic_num = atomic_num
        self._neighbors: list["_FakeRDKitAtom"] = []

    def GetIdx(self) -> int:
        return self._idx

    def GetAtomicNum(self) -> int:
        return self._atomic_num

    def GetNeighbors(self):
        return list(self._neighbors)

    def GetDegree(self) -> int:
        return len(self._neighbors)


class _FakeRDKitMol:
    def __init__(self) -> None:
        self._atoms = [_FakeRDKitAtom(idx) for idx in range(4)]
        self._bonds = [
            _FakeRDKitBond(0, 1, in_ring=True),
            _FakeRDKitBond(1, 2, in_ring=False),
            _FakeRDKitBond(2, 3, in_ring=True),
        ]
        self._atoms[0]._neighbors = [self._atoms[1]]
        self._atoms[1]._neighbors = [self._atoms[0], self._atoms[2]]
        self._atoms[2]._neighbors = [self._atoms[1], self._atoms[3]]
        self._atoms[3]._neighbors = [self._atoms[2]]

    def GetBonds(self):
        return list(self._bonds)

    def GetAtomWithIdx(self, idx: int):
        return self._atoms[idx]


class _FakeLigandAtomsForBondDetection(_FakeSelectedAtomGroup):
    def __init__(self) -> None:
        atoms = [
            _FakeAtom(segid="L", resid=1, resname="LIG", name="C1", index=0),
            _FakeAtom(segid="L", resid=1, resname="LIG", name="C2", index=1),
            _FakeAtom(segid="L", resid=1, resname="LIG", name="C3", index=2),
            _FakeAtom(segid="L", resid=1, resname="LIG", name="C4", index=3),
        ]
        super().__init__(atoms)
        self._mol = _FakeRDKitMol()

    def convert_to(self, target: str):
        assert target == "RDKIT"
        return self._mol


class _FakeBridgeTrajectory:
    def __init__(self, universe) -> None:
        self.universe = universe
        self.frames = [
            SimpleNamespace(frame=0, time=0.0),
            SimpleNamespace(frame=1, time=2.0),
        ]

    def __getitem__(self, item):
        if isinstance(item, slice):
            frames = self.frames[item]
            universe = self.universe

            class _Slice:
                def __iter__(self_nonlocal):
                    for frame in frames:
                        universe.current_frame = frame.frame
                        yield frame

            return _Slice()
        return self.frames[item]


class _FakeBridgeUniverse:
    def __init__(self, top_path: Path, traj_path: Path) -> None:
        self.top_path = Path(top_path)
        self.traj_path = Path(traj_path)
        self.current_frame = 0
        self.trajectory = _FakeBridgeTrajectory(self)
        self._protein_pos_atoms = [_FakeAtom(segid="A", resid=127, resname="ARG", name="NH1", index=0)]
        self._protein_neg_atoms = [_FakeAtom(segid="A", resid=53, resname="GLU", name="OE1", index=1)]
        self._ligand_pos_atoms = [_FakeAtom(segid="L", resid=1, resname="LIG", name="N1", index=2)]
        self._ligand_neg_atoms = [_FakeAtom(segid="L", resid=1, resname="LIG", name="O1", index=3)]
        self._ligand_atoms = self._ligand_pos_atoms + self._ligand_neg_atoms
        self._protein_atoms = self._protein_pos_atoms + self._protein_neg_atoms
        self._water_atoms = [_FakeAtom(segid="W", resid=101, resname="WAT", name="O", index=4)]
        self._protein_pos_positions = {0: np.array([[0.0, 0.0, 0.0]]), 1: np.array([[0.0, 0.0, 0.0]])}
        self._protein_neg_positions = {0: np.array([[9.0, 9.0, 9.0]]), 1: np.array([[1.0, 1.0, 0.0]])}
        self._ligand_pos_positions = {0: np.array([[8.0, 8.0, 8.0]]), 1: np.array([[0.0, 3.2, 0.0]])}
        self._ligand_neg_positions = {0: np.array([[0.0, 3.1, 0.0]]), 1: np.array([[8.0, 8.0, 8.0]])}
        self._ligand_positions = {
            0: np.array([[0.0, 3.1, 0.0], [8.0, 8.0, 8.0]]),
            1: np.array([[0.0, 3.2, 0.0], [8.0, 8.0, 8.0]]),
        }
        self._protein_positions = {
            0: np.array([[0.0, 0.0, 0.0], [9.0, 9.0, 9.0]]),
            1: np.array([[0.0, 0.0, 0.0], [1.0, 1.0, 0.0]]),
        }
        self._water_positions = {0: np.array([[0.0, 1.5, 0.0]]), 1: np.array([[6.0, 6.0, 6.0]])}

    def _dynamic_group(self, atoms: list[_FakeAtom], positions_by_frame: dict[int, np.ndarray]):
        universe = self

        class _DynamicGroup(_FakeAtomGroup):
            def __init__(self) -> None:
                super().__init__(len(atoms))
                self.atoms = atoms

            @property
            def positions(self) -> np.ndarray:
                return positions_by_frame[universe.current_frame]

        return _DynamicGroup()

    def select_atoms(self, selection: str):
        if selection == bridges_analysis.PROTEIN_POSITIVE_SELECTION:
            return self._dynamic_group(self._protein_pos_atoms, self._protein_pos_positions)
        if selection == bridges_analysis.PROTEIN_NEGATIVE_SELECTION:
            return self._dynamic_group(self._protein_neg_atoms, self._protein_neg_positions)
        if selection == "resname LIG and name N*":
            return self._dynamic_group(self._ligand_pos_atoms, self._ligand_pos_positions)
        if selection == "resname LIG and (name O* or name S*)":
            return self._dynamic_group(self._ligand_neg_atoms, self._ligand_neg_positions)
        if selection == "resname LIG":
            return self._dynamic_group(self._ligand_atoms, self._ligand_positions)
        if selection == "protein":
            return self._dynamic_group(self._protein_atoms, self._protein_positions)
        if selection == "(resname WAT HOH H2O TIP3 TIP4 TIP5 SOL) and (name O or name OW or name OH2)":
            return self._dynamic_group(self._water_atoms, self._water_positions)
        raise AssertionError(f"Unexpected selection: {selection}")


def _make_contacts_node(tmp_path: Path, **kwargs) -> ProteinLigandContacts:
    node = ProteinLigandContacts("protein_ligand_contacts", logger=False, **kwargs)
    node.work_dir = tmp_path / "work"
    node.work_dir.mkdir()
    return node


def _make_rotatable_bond_node(tmp_path: Path, **kwargs) -> LigandRotatableBondDihedrals:
    node = LigandRotatableBondDihedrals("ligand_rotatable_bond_dihedrals", logger=False, **kwargs)
    node.work_dir = tmp_path / "work"
    node.work_dir.mkdir()
    return node


def _make_salt_bridge_node(tmp_path: Path, **kwargs) -> ProteinLigandSaltBridgeAnalysis:
    node = ProteinLigandSaltBridgeAnalysis("protein_ligand_salt_bridges", logger=False, **kwargs)
    node.work_dir = tmp_path / "work"
    node.work_dir.mkdir()
    return node


def _make_water_bridge_node(tmp_path: Path, **kwargs) -> ProteinLigandWaterBridgeAnalysis:
    node = ProteinLigandWaterBridgeAnalysis("protein_ligand_water_bridges", logger=False, **kwargs)
    node.work_dir = tmp_path / "work"
    node.work_dir.mkdir()
    return node


def _make_contact_summary_node(tmp_path: Path, **kwargs) -> ContactFrequencySummary:
    node = ContactFrequencySummary("contact_frequency_summary", logger=False, **kwargs)
    node.work_dir = tmp_path / "work"
    node.work_dir.mkdir()
    return node


def _make_contact_barcode_node(tmp_path: Path, **kwargs) -> ContactBarcodePlot:
    require_matplotlib()
    node = ContactBarcodePlot("contact_barcode", logger=False, **kwargs)
    node.work_dir = tmp_path / "work"
    node.work_dir.mkdir()
    return node


def _make_analysis_report_node(tmp_path: Path, **kwargs) -> AnalysisHTMLReport:
    node = AnalysisHTMLReport("analysis_report", logger=False, **kwargs)
    node.work_dir = tmp_path / "work"
    node.work_dir.mkdir()
    return node


def _write_prolif_contacts_csv(path: Path) -> None:
    dataframe = pd.DataFrame(
        {
            ("LIG", "A:TYR32", "HBDonor", "(1,)"): [True, False, True],
            ("LIG", "A:ARG54", "Hydrophobic", "(3,)"): [False, True, True],
        },
        index=pd.Index([0, 1, 2], name="frame"),
    )
    dataframe.columns = pd.MultiIndex.from_tuples(
        dataframe.columns,
        names=["ligand", "protein", "interaction", "atoms"],
    )
    dataframe.to_csv(path)


def test_densify_counts_uses_the_frame_index_to_fill_zero_frames() -> None:
    """The zero-fill that keeps event-derived averages honest.

    This helper used to be ``report._count_by_frame``, private to the report,
    while the collector re-derived a worse version that dropped zero-event
    frames entirely. Both now share ``amberscope.analysis.frames``.
    """
    dataframe = pd.DataFrame(
        [
            {"frame": 0, "time_ps": 0.0, "value": 1},
            {"frame": 2, "time_ps": 4.0, "value": 1},
        ]
    )
    index = pd.DataFrame(
        [
            {"frame": 0, "time_ps": 0.0},
            {"frame": 1, "time_ps": 2.0},
            {"frame": 2, "time_ps": 4.0},
        ]
    )

    result = densify_counts(dataframe, name="n_hbonds", index=index)

    assert result is not None
    assert result.to_dict(orient="records") == [
        {"frame": 0, "time_ps": 0.0, "n_hbonds": 1},
        {"frame": 1, "time_ps": 2.0, "n_hbonds": 0},
        {"frame": 2, "time_ps": 4.0, "n_hbonds": 1},
    ]


def test_proteinligandcontacts_writes_csv(tmp_path: Path, monkeypatch) -> None:
    require_prolif()
    top_path = tmp_path / "binder_demo.parm7"
    traj_path = tmp_path / "binder_demo.nc"
    top_path.write_text("parm\n", encoding="utf-8")
    traj_path.write_text("traj\n", encoding="utf-8")

    monkeypatch.setattr(prolif_contacts_analysis, "prolif", SimpleNamespace())
    node = _make_contacts_node(
        tmp_path,
        ligand_selection="resname LIG",
        protein_selection="protein",
        interactions=["Hydrophobic", "HBDonor"],
        start=1,
        stop=10,
        step=2,
        n_jobs=4,
        parallel_strategy="queue",
    )
    node.input_artifacts = ArtifactContainer(
        "sys",
        [BinderLigandTopology(top_path), BinderLigandTrajectoryNC(traj_path)],
    )

    monkeypatch.setattr(prolif_contacts_analysis.mda, "Universe", _FakeUniverse)

    calls: list[dict[str, object]] = []

    class _FakeDataFrame:
        def to_csv(self, path: Path) -> None:
            Path(path).write_text("frame,contact\n0,True\n", encoding="utf-8")

    class _FakeFingerprint:
        def __init__(self, interactions):
            calls.append({"interactions": interactions})

        def run(self, trajectory_slice, ligand_atoms, protein_atoms, *, progress, n_jobs, parallel_strategy):
            calls[-1]["trajectory_slice"] = trajectory_slice
            calls[-1]["ligand_atoms"] = ligand_atoms
            calls[-1]["protein_atoms"] = protein_atoms
            calls[-1]["progress"] = progress
            calls[-1]["n_jobs"] = n_jobs
            calls[-1]["parallel_strategy"] = parallel_strategy

        def to_dataframe(self) -> _FakeDataFrame:
            return _FakeDataFrame()

    class _FakeLigPlot:
        @staticmethod
        def save(path: Path, **kwargs) -> None:
            calls[-1]["width"] = kwargs["width"]
            calls[-1]["height"] = kwargs["height"]
            calls[-1]["fontsize"] = kwargs["fontsize"]
            calls[-1]["show_interaction_data"] = kwargs["show_interaction_data"]
            Path(path).write_text("<html>network</html>\n", encoding="utf-8")

    class _FakeLigNetwork:
        @staticmethod
        def from_fingerprint(
            *,
            fp,
            ligand_mol,
            kind,
            frame,
            display_all,
            threshold,
        ):
            calls[-1]["fp"] = fp
            calls[-1]["ligand_mol"] = ligand_mol
            calls[-1]["kind"] = kind
            calls[-1]["frame"] = frame
            calls[-1]["display_all"] = display_all
            calls[-1]["threshold"] = threshold
            return _FakeLigPlot()

    monkeypatch.setattr(
        prolif_contacts_analysis,
        "prolif",
        SimpleNamespace(Fingerprint=_FakeFingerprint, Molecule=SimpleNamespace(from_mda=lambda ag: "ligand_mol")),
    )
    import sys
    import types

    fake_network_module = types.ModuleType("prolif.plotting.network")
    fake_network_module.LigNetwork = _FakeLigNetwork  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "prolif.plotting.network", fake_network_module)

    result = node._run(cwd=tmp_path, sysname="sys")

    assert len(calls) == 1
    assert calls[0]["interactions"] == ["Hydrophobic", "HBDonor"]
    assert calls[0]["progress"] is False
    assert calls[0]["n_jobs"] == 4
    assert calls[0]["parallel_strategy"] == "queue"
    assert calls[0]["fp"].__class__ is _FakeFingerprint
    assert calls[0]["ligand_mol"] == "ligand_mol"
    assert calls[0]["kind"] == "aggregate"
    assert calls[0]["frame"] == 0
    assert calls[0]["display_all"] is False
    assert calls[0]["threshold"] == 0.3
    out_csv = node.work_dir / "prolif-contacts.csv"
    out_html = node.work_dir / "prolif-lignetwork.html"
    assert out_csv.exists()
    assert out_html.exists()
    assert out_csv.read_text(encoding="utf-8") == "frame,contact\n0,True\n"
    assert out_html.read_text(encoding="utf-8") == "<html>network</html>\n"

    out_csvs = result.get_as_list("ProLIFContactsCSVFile")
    assert len(out_csvs) == 1
    assert out_csvs[0].filepath == out_csv
    out_htmls = result.get_as_list("ProLIFLigNetworkHTML")
    assert len(out_htmls) == 1
    assert out_htmls[0].filepath == out_html


def test_proteinligandcontacts_rejects_empty_protein_selection(tmp_path: Path, monkeypatch) -> None:
    require_prolif()
    top_path = tmp_path / "binder_demo.parm7"
    traj_path = tmp_path / "binder_demo.nc"
    top_path.write_text("parm\n", encoding="utf-8")
    traj_path.write_text("traj\n", encoding="utf-8")

    monkeypatch.setattr(prolif_contacts_analysis, "prolif", SimpleNamespace(Fingerprint=object))
    node = _make_contacts_node(tmp_path, protein_selection="name BAD")
    node.input_artifacts = ArtifactContainer(
        "sys",
        [BinderLigandTopology(top_path), BinderLigandTrajectoryNC(traj_path)],
    )

    monkeypatch.setattr(prolif_contacts_analysis.mda, "Universe", _FakeUniverse)

    with pytest.raises(ValueError, match="Protein selection matched 0 atoms"):
        node._run(cwd=tmp_path, sysname="sys")


def test_proteinligandcontacts_syncs_n_jobs_and_compute_cores() -> None:
    require_prolif()
    node = ProteinLigandContacts(
        "protein_ligand_contacts",
        logger=False,
        compute=ResourceRequest(cores=4),
    )
    assert node.compute.cores == 4
    assert node.n_jobs == 4

    node2 = ProteinLigandContacts(
        "protein_ligand_contacts_2",
        logger=False,
        n_jobs=3,
    )
    assert node2.compute == ResourceRequest(cores=3)
    assert node2.n_jobs == 3

    node3 = ProteinLigandContacts("protein_ligand_contacts_default", logger=False)
    assert node3.compute.cores == 1
    assert node3.n_jobs == 1

    with pytest.raises(ValueError, match="conflicting CPU settings"):
        ProteinLigandContacts(
            "protein_ligand_contacts_3",
            logger=False,
            compute=ResourceRequest(cores=2),
            n_jobs=4,
        )


@pytest.mark.parametrize("retired", ["min_cores", "cores"])
def test_proteinligandcontacts_refuses_retired_resource_kwargs(retired: str) -> None:
    """amberstudio #138 retired the per-node resource kwargs; the node must not swallow them."""
    require_prolif()
    with pytest.raises(TypeError, match="no longer worknode arguments"):
        ProteinLigandContacts("protein_ligand_contacts_retired", logger=False, **{retired: 4})


def test_contacts_factory_requests_contacts_cores() -> None:
    """The spec knob reaches the scheduler as ``compute``, not as a retired kwarg."""
    require_prolif()
    from amberscope.injection.spec import AnalysisSpec, _contacts

    spec = AnalysisSpec.contacts(contacts_cores=3)
    node = _contacts(spec, "contacts_probe", None)
    assert node.compute == ResourceRequest(cores=3)
    assert node.n_jobs == 3


def test_ligand_rotatable_bond_dihedrals_writes_csv(tmp_path: Path, monkeypatch) -> None:
    top_path = tmp_path / "binder_demo.parm7"
    traj_path = tmp_path / "binder_demo.nc"
    top_path.write_text("parm\n", encoding="utf-8")
    traj_path.write_text("traj\n", encoding="utf-8")

    node = _make_rotatable_bond_node(tmp_path)
    node.input_artifacts = ArtifactContainer(
        "sys",
        [BinderLigandTopology(top_path), BinderLigandTrajectoryNC(traj_path)],
    )

    monkeypatch.setattr(dihedrals_analysis.mda, "Universe", _FakeRotatableUniverse)
    monkeypatch.setattr(
        dihedrals_analysis,
        "_find_ligand_rotatable_dihedrals",
        lambda ligand_atoms: [
            {
                "bond_index": 0,
                "atom_indices": (0, 1, 2, 3),
                "atom_names": ("C1", "C2", "C3", "C4"),
                "bond_label": "C2-C3",
                "torsion_label": "C1-C2-C3-C4",
            }
        ],
    )
    monkeypatch.setattr(
        dihedrals_analysis,
        "_build_rotatable_bond_diagram_rows",
        lambda ligand_atoms, dihedral_specs: [[0, "C2-C3", "C1-C2-C3-C4", "<svg>torsion</svg>"]],
    )

    result = node._run(cwd=tmp_path, sysname="sys")

    out_csvs = result.get_as_list("LigandRotatableBondDihedralsCSVFile")
    assert len(out_csvs) == 1
    dataframe = pd.read_csv(out_csvs[0].filepath)
    assert list(dataframe["bond_label"].unique()) == ["C2-C3"]
    assert len(dataframe) == 2
    assert np.allclose(np.abs(dataframe["angle_deg"]), [45.0, 45.0])

    out_diagram_csvs = result.get_as_list("LigandRotatableBondDihedralDiagramsCSVFile")
    assert len(out_diagram_csvs) == 1
    diagram_df = pd.read_csv(out_diagram_csvs[0].filepath)
    assert list(diagram_df["torsion_label"].unique()) == ["C1-C2-C3-C4"]


def test_find_ligand_rotatable_dihedrals_includes_non_ring_bonds() -> None:
    ligand_atoms = _FakeLigandAtomsForBondDetection()

    dihedral_specs = dihedrals_analysis._find_ligand_rotatable_dihedrals(ligand_atoms)

    assert len(dihedral_specs) == 1
    assert dihedral_specs[0]["bond_atom_indices"] == (1, 2)
    assert dihedral_specs[0]["bond_label"] == "C2-C3"
    assert dihedral_specs[0]["torsion_label"] == "C1-C2-C3-C4"


def test_proteinligandsaltbridgeanalysis_writes_csv(tmp_path: Path, monkeypatch) -> None:
    top_path = tmp_path / "binder_demo.parm7"
    traj_path = tmp_path / "binder_demo.nc"
    top_path.write_text("parm\n", encoding="utf-8")
    traj_path.write_text("traj\n", encoding="utf-8")

    node = _make_salt_bridge_node(tmp_path)
    node.input_artifacts = ArtifactContainer(
        "sys", [BinderLigandTopology(top_path), BinderLigandTrajectoryNC(traj_path)]
    )

    monkeypatch.setattr(bridges_analysis.mda, "Universe", _FakeBridgeUniverse)

    result = node._run(cwd=tmp_path, sysname="sys")
    out_csvs = result.get_as_list("ProteinLigandSaltBridgeCSVFile")
    assert len(out_csvs) == 1
    dataframe = pd.read_csv(out_csvs[0].filepath)
    assert len(dataframe) == 3
    assert set(dataframe["protein_role"]) == {"protein_positive", "protein_negative"}


def test_proteinligandwaterbridgeanalysis_writes_csv(tmp_path: Path, monkeypatch) -> None:
    top_path = tmp_path / "binder_demo.parm7"
    traj_path = tmp_path / "binder_demo.nc"
    top_path.write_text("parm\n", encoding="utf-8")
    traj_path.write_text("traj\n", encoding="utf-8")

    node = _make_water_bridge_node(tmp_path)
    node.input_artifacts = ArtifactContainer(
        "sys", [BinderLigandTopology(top_path), BinderLigandTrajectoryNC(traj_path)]
    )

    monkeypatch.setattr(bridges_analysis.mda, "Universe", _FakeBridgeUniverse)

    result = node._run(cwd=tmp_path, sysname="sys")
    out_csvs = result.get_as_list("ProteinLigandWaterBridgeCSVFile")
    assert len(out_csvs) == 1
    dataframe = pd.read_csv(out_csvs[0].filepath)
    assert len(dataframe) == 1
    assert list(dataframe["water_resid"]) == [101]


def _real_bridge_universe(*, ligand_charges: tuple[float, float], box, water_shift=(0.0, 0.0, 0.0)):
    """A real one-frame MDAnalysis universe: Arg and Glu, a two-atom ligand, one water.

    The ligand N sits 3 A from the Glu carboxylate *and* from the Glu backbone O; the
    ligand O sits 3 A from the Arg guanidinium.  The water oxygen is 2 A from both
    solutes before ``water_shift`` is added.
    """
    import MDAnalysis as mda

    names = ["NH1", "CA", "OE1", "O", "N1", "O1", "O"]
    resnames = ["ARG", "GLU", "LIG", "WAT"]
    universe = mda.Universe.empty(7, n_residues=4, atom_resindex=[0, 0, 1, 1, 2, 2, 3], trajectory=True)
    universe.add_TopologyAttr("names", names)
    universe.add_TopologyAttr("resnames", resnames)
    universe.add_TopologyAttr("resids", [1, 2, 3, 4])
    universe.add_TopologyAttr("segids", ["SYSTEM"])
    universe.add_TopologyAttr("charges", [1.0, 0.0, -1.0, 0.0, *ligand_charges, 0.0])
    universe.atoms.positions = np.array(
        [
            [0.0, 0.0, 0.0],  # ARG NH1
            [0.0, 9.0, 0.0],  # ARG CA
            [12.0, 0.0, 0.0],  # GLU OE1
            [9.0, 3.0, 0.0],  # GLU backbone O
            [9.0, 0.0, 0.0],  # LIG N1
            [3.0, 0.0, 0.0],  # LIG O1
            [1.5, 1.3, 0.0],  # WAT O
        ]
    ) + np.array([[0.0, 0.0, 0.0]] * 6 + [list(water_shift)])
    universe.dimensions = box
    return universe


_TRUNCATED_OCTAHEDRON = [40.0, 40.0, 40.0, 109.4712190, 109.4712190, 109.4712190]


def _run_bridge_node_on(node, universe, tmp_path: Path, monkeypatch) -> pd.DataFrame:
    top_path = tmp_path / "binder_demo.parm7"
    traj_path = tmp_path / "binder_demo.nc"
    top_path.write_text("parm\n", encoding="utf-8")
    traj_path.write_text("traj\n", encoding="utf-8")
    node.input_artifacts = ArtifactContainer(
        "sys", [BinderLigandTopology(top_path), BinderLigandTrajectoryNC(traj_path)]
    )
    monkeypatch.setattr(bridges_analysis.mda, "Universe", lambda *args, **kwargs: universe)
    result = node._run(cwd=tmp_path, sysname="sys")
    return pd.read_csv(next(iter(result.values()))[0].filepath)


@pytest.mark.parametrize("cells", [(0, 0, 0), (0, 0, 1), (1, -1, 2)])
def test_water_bridge_is_found_through_the_periodic_box(tmp_path: Path, monkeypatch, cells) -> None:
    """A wrapped water is stored lattice vectors away from the solute it touches."""
    from MDAnalysis.lib.mdamath import triclinic_vectors

    shift = np.array(cells) @ triclinic_vectors(np.array(_TRUNCATED_OCTAHEDRON, dtype=np.float32))
    universe = _real_bridge_universe(ligand_charges=(0.0, 0.0), box=_TRUNCATED_OCTAHEDRON, water_shift=shift)
    frame = _run_bridge_node_on(_make_water_bridge_node(tmp_path), universe, tmp_path, monkeypatch)
    assert list(frame["water_resid"]) == [4]
    assert frame["ligand_min_distance_angstrom"].iloc[0] == pytest.approx(1.985, abs=2e-3)
    assert frame["protein_min_distance_angstrom"].iloc[0] == pytest.approx(1.985, abs=2e-3)


def test_water_bridge_without_a_box_uses_plain_distances(tmp_path: Path, monkeypatch) -> None:
    universe = _real_bridge_universe(ligand_charges=(0.0, 0.0), box=None, water_shift=(40.0, 0.0, 0.0))
    frame = _run_bridge_node_on(_make_water_bridge_node(tmp_path), universe, tmp_path, monkeypatch)
    assert frame.empty


def test_salt_bridge_is_not_reported_for_a_neutral_ligand(tmp_path: Path, monkeypatch) -> None:
    universe = _real_bridge_universe(ligand_charges=(-0.4, 0.4), box=_TRUNCATED_OCTAHEDRON)
    frame = _run_bridge_node_on(_make_salt_bridge_node(tmp_path), universe, tmp_path, monkeypatch)
    assert frame.empty


def test_salt_bridge_role_follows_the_ligand_net_charge(tmp_path: Path, monkeypatch) -> None:
    """A cation pairs with the carboxylate only: not with Arg, and not with a backbone O."""
    universe = _real_bridge_universe(ligand_charges=(0.8, 0.2), box=_TRUNCATED_OCTAHEDRON)
    frame = _run_bridge_node_on(_make_salt_bridge_node(tmp_path), universe, tmp_path, monkeypatch)
    assert list(frame["protein_role"]) == ["protein_negative"]
    assert list(frame["protein_name"]) == ["OE1"]


def test_salt_bridge_charge_test_can_be_switched_off(tmp_path: Path, monkeypatch) -> None:
    universe = _real_bridge_universe(ligand_charges=(-0.4, 0.4), box=_TRUNCATED_OCTAHEDRON)
    node = _make_salt_bridge_node(tmp_path, ligand_charge_threshold=None)
    frame = _run_bridge_node_on(node, universe, tmp_path, monkeypatch)
    assert sorted(zip(frame["protein_name"], frame["ligand_name"], strict=True)) == [("NH1", "O1"), ("OE1", "N1")]


def test_salt_bridge_is_found_through_the_periodic_box(tmp_path: Path, monkeypatch) -> None:
    from MDAnalysis.lib.mdamath import triclinic_vectors

    universe = _real_bridge_universe(ligand_charges=(0.8, 0.2), box=_TRUNCATED_OCTAHEDRON)
    ligand = universe.select_atoms("resname LIG")
    ligand.positions = ligand.positions + triclinic_vectors(np.array(_TRUNCATED_OCTAHEDRON, dtype=np.float32))[1]
    frame = _run_bridge_node_on(_make_salt_bridge_node(tmp_path), universe, tmp_path, monkeypatch)
    assert list(frame["protein_name"]) == ["OE1"]
    assert frame["distance_angstrom"].iloc[0] == pytest.approx(3.0, abs=2e-3)


def test_contact_frequency_summary_writes_ranked_csv(tmp_path: Path) -> None:
    in_csv = tmp_path / "prolif-contacts.csv"
    _write_prolif_contacts_csv(in_csv)

    node = _make_contact_summary_node(tmp_path, min_occupancy=0.5)
    node.input_artifacts = ArtifactContainer("sys", [ProLIFContactsCSVFile(in_csv)])

    result = node._run(cwd=tmp_path, sysname="sys")

    out_csv = node.work_dir / "contact-frequency-summary.csv"
    assert out_csv.exists()
    lines = out_csv.read_text(encoding="utf-8").splitlines()
    assert lines[0] == "ligand,protein,interaction,atoms,n_frames,occupancy_fraction,occupancy_percent,contact_label"
    assert 'LIG,A:ARG54,Hydrophobic,"(3,)",2,0.6666666666666666,66.66666666666666,A:ARG54|Hydrophobic' in lines[1:]
    assert 'LIG,A:TYR32,HBDonor,"(1,)",2,0.6666666666666666,66.66666666666666,A:TYR32|HBDonor' in lines[1:]

    out_csvs = result.get_as_list("ContactFrequencySummaryCSVFile")
    assert len(out_csvs) == 1
    assert out_csvs[0].filepath == out_csv


def test_contact_frequency_summary_leaves_atoms_blank_for_a_three_level_prolif_table(tmp_path: Path) -> None:
    """ProLIF's own table has no atoms level; the reader's placeholder must not pass for one."""
    in_csv = tmp_path / "prolif-contacts.csv"
    dataframe = pd.DataFrame(
        {
            ("LIG1.0", "VAL93.0", "HBAcceptor"): [True, True, False],
            ("LIG1.0", "ARG13.0", "VdWContact"): [True, False, False],
        },
        index=pd.Index([0, 1, 2], name="Frame"),
    )
    dataframe.columns = pd.MultiIndex.from_tuples(dataframe.columns, names=["ligand", "protein", "interaction"])
    dataframe.to_csv(in_csv)

    node = _make_contact_summary_node(tmp_path, min_occupancy=0.0)
    node.input_artifacts = ArtifactContainer("sys", [ProLIFContactsCSVFile(in_csv)])
    node._run(cwd=tmp_path, sysname="sys")

    summary = pd.read_csv(node.work_dir / "contact-frequency-summary.csv")
    assert summary["atoms"].isna().all()
    assert dict(zip(summary["protein"], summary["n_frames"], strict=True)) == {"VAL93.0": 2, "ARG13.0": 1}


def test_contact_frequency_summary_writes_block_summary_csv(tmp_path: Path) -> None:
    in_csv = tmp_path / "prolif-contacts.csv"
    _write_prolif_contacts_csv(in_csv)

    node = _make_contact_summary_node(
        tmp_path,
        min_occupancy=0.0,
        block_average=True,
        n_blocks=3,
    )
    node.input_artifacts = ArtifactContainer("sys", [ProLIFContactsCSVFile(in_csv)])

    result = node._run(cwd=tmp_path, sysname="sys")

    out_csv = node.work_dir / "contact-frequency-block-summary.csv"
    assert out_csv.exists()
    block_df = pd.read_csv(out_csv)
    assert {"ligand", "protein", "interaction", "block_index", "block_mean", "mean", "ci_low", "ci_high"} <= set(
        block_df.columns
    )
    assert len(result.get_as_list("ContactFrequencyBlockSummaryCSVFile")) == 1


def test_analysis_html_report_writes_self_contained_html(tmp_path: Path) -> None:
    require_plotly()
    ligand_rmsd = tmp_path / "ligand-rmsd.dat"
    ligand_rmsd.write_text("# frame time_ps ligand_rmsd_angstrom\n0 0.0 1.0\n1 2.0 1.5\n", encoding="utf-8")

    protein_rmsd = tmp_path / "protein-rmsd.dat"
    protein_rmsd.write_text("# frame time_ps protein_rmsd_angstrom\n0 0.0 0.8\n1 2.0 1.1\n", encoding="utf-8")

    binding_site_rmsd = tmp_path / "binding-site-rmsd.dat"
    binding_site_rmsd.write_text(
        "# frame time_ps binding_site_rmsd_angstrom\n0 0.0 0.6\n1 2.0 0.9\n",
        encoding="utf-8",
    )

    prolif_csv = tmp_path / "prolif-contacts.csv"
    _write_prolif_contacts_csv(prolif_csv)

    prolif_html = tmp_path / "prolif-lignetwork.html"
    prolif_html.write_text("<html><body>LigNetwork</body></html>", encoding="utf-8")

    contact_summary = tmp_path / "contact-frequency-summary.csv"
    pd.DataFrame(
        [
            {
                "ligand": "LIG",
                "protein": "A:TYR32",
                "interaction": "HBDonor",
                "atoms": "(1,)",
                "n_frames": 2,
                "occupancy_fraction": 2 / 3,
                "occupancy_percent": 66.7,
                "contact_label": "A:TYR32|HBDonor",
            }
        ]
    ).to_csv(contact_summary, index=False)

    barcode_png = tmp_path / "contact-barcode.png"
    barcode_png.write_bytes(
        b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
        b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDAT\x08\xd7c\xf8\x0f"
        b"\x00\x01\x01\x01\x00\x18\xdd\x8d\xb1\x00\x00\x00\x00IEND\xaeB`\x82"
    )

    binding_site_rmsf = tmp_path / "binding-site-rmsf.csv"
    pd.DataFrame(
        [
            {"segid": "A", "resid": 41, "resname": "HIS", "n_atoms": 2, "rmsf_angstrom": 1.0},
            {"segid": "A", "resid": 54, "resname": "ARG", "n_atoms": 1, "rmsf_angstrom": 1.2},
        ]
    ).to_csv(binding_site_rmsf, index=False)

    binding_site_rmsd_block = tmp_path / "binding-site-rmsd-block-summary.csv"
    pd.DataFrame(
        [
            {
                "metric": "binding_site_rmsd_angstrom",
                "block_index": 0,
                "block_start_frame": 0,
                "block_end_frame": 1,
                "block_n_samples": 2,
                "n_blocks": 1,
                "n_samples_used": 2,
                "confidence_level": 0.95,
                "block_mean": 0.75,
                "mean": 0.75,
                "sd_block_means": 0.0,
                "sem_block_means": 0.0,
                "t_critical": 0.0,
                "ci_low": 0.75,
                "ci_high": 0.75,
            }
        ]
    ).to_csv(binding_site_rmsd_block, index=False)

    protein_ligand_hbonds = tmp_path / "protein-ligand-hbonds.csv"
    pd.DataFrame(
        [
            {
                "frame": 0,
                "time_ps": 0.0,
                "donor_index": 0,
                "donor_segid": "A",
                "donor_resid": 41,
                "donor_resname": "HIS",
                "donor_name": "ND1",
                "hydrogen_index": 1,
                "hydrogen_segid": "A",
                "hydrogen_resid": 41,
                "hydrogen_resname": "HIS",
                "hydrogen_name": "HD1",
                "acceptor_index": 2,
                "acceptor_segid": "L",
                "acceptor_resid": 1,
                "acceptor_resname": "LIG",
                "acceptor_name": "O1",
                "distance_angstrom": 2.8,
                "angle_deg": 162.0,
            },
            {
                "frame": 1,
                "time_ps": 2.0,
                "donor_index": 3,
                "donor_segid": "A",
                "donor_resid": 54,
                "donor_resname": "ARG",
                "donor_name": "NH1",
                "hydrogen_index": 4,
                "hydrogen_segid": "A",
                "hydrogen_resid": 54,
                "hydrogen_resname": "ARG",
                "hydrogen_name": "HH11",
                "acceptor_index": 2,
                "acceptor_segid": "L",
                "acceptor_resid": 1,
                "acceptor_resname": "LIG",
                "acceptor_name": "O1",
                "distance_angstrom": 2.9,
                "angle_deg": 155.0,
            },
        ]
    ).to_csv(protein_ligand_hbonds, index=False)

    watpocket_csv = tmp_path / "watpocket.csv"
    pd.DataFrame(
        [
            {"frame": 0, "resnums": "101 205", "total_count": 2},
            {"frame": 1, "resnums": "205", "total_count": 1},
        ]
    ).to_csv(watpocket_csv, index=False)

    protein_ligand_salt_bridges = tmp_path / "protein-ligand-salt-bridges.csv"
    pd.DataFrame(
        [
            {
                "frame": 0,
                "time_ps": 0.0,
                "protein_role": "protein_positive",
                "protein_index": 0,
                "protein_segid": "A",
                "protein_resid": 127,
                "protein_resname": "ARG",
                "protein_name": "NH1",
                "ligand_role": "ligand_negative",
                "ligand_index": 3,
                "ligand_segid": "L",
                "ligand_resid": 1,
                "ligand_resname": "LIG",
                "ligand_name": "O1",
                "distance_angstrom": 3.1,
            }
        ]
    ).to_csv(protein_ligand_salt_bridges, index=False)

    protein_ligand_water_bridges = tmp_path / "protein-ligand-water-bridges.csv"
    pd.DataFrame(
        [
            {
                "frame": 0,
                "time_ps": 0.0,
                "water_index": 4,
                "water_segid": "W",
                "water_resid": 101,
                "water_resname": "WAT",
                "water_name": "O",
                "ligand_min_distance_angstrom": 2.8,
                "protein_min_distance_angstrom": 2.2,
            }
        ]
    ).to_csv(protein_ligand_water_bridges, index=False)

    ligand_rotatable_bond_dihedrals = tmp_path / "ligand-rotatable-bond-dihedrals.csv"
    pd.DataFrame(
        [
            {
                "frame": 0,
                "time_ps": 0.0,
                "bond_index": 0,
                "bond_label": "C2-C3",
                "torsion_label": "C1-C2-C3-C4",
                "atom1_idx": 0,
                "atom2_idx": 1,
                "atom3_idx": 2,
                "atom4_idx": 3,
                "atom1_name": "C1",
                "atom2_name": "C2",
                "atom3_name": "C3",
                "atom4_name": "C4",
                "angle_deg": -60.0,
            },
            {
                "frame": 1,
                "time_ps": 2.0,
                "bond_index": 0,
                "bond_label": "C2-C3",
                "torsion_label": "C1-C2-C3-C4",
                "atom1_idx": 0,
                "atom2_idx": 1,
                "atom3_idx": 2,
                "atom4_idx": 3,
                "atom1_name": "C1",
                "atom2_name": "C2",
                "atom3_name": "C3",
                "atom4_name": "C4",
                "angle_deg": 60.0,
            },
        ]
    ).to_csv(ligand_rotatable_bond_dihedrals, index=False)

    ligand_rotatable_bond_dihedral_diagrams = tmp_path / "ligand-rotatable-bond-dihedral-diagrams.csv"
    pd.DataFrame(
        [
            {
                "bond_index": 0,
                "bond_label": "C2-C3",
                "torsion_label": "C1-C2-C3-C4",
                "svg": "<svg><text>C1 C2 C3 C4</text></svg>",
            }
        ]
    ).to_csv(ligand_rotatable_bond_dihedral_diagrams, index=False)

    node = _make_analysis_report_node(tmp_path)
    node.input_artifacts = ArtifactContainer(
        "sys",
        [
            LigandRMSDDataFile(ligand_rmsd),
            ProteinRMSDDataFile(protein_rmsd),
            BindingSiteRMSDDataFile(binding_site_rmsd),
            BindingSiteRMSDBlockSummaryCSVFile(binding_site_rmsd_block),
            ProLIFContactsCSVFile(prolif_csv),
            ProLIFLigNetworkHTML(prolif_html),
            ContactFrequencySummaryCSVFile(contact_summary),
            ContactBarcodePlotPNG(barcode_png),
            ProteinLigandHBondCSVFile(protein_ligand_hbonds),
            ProteinLigandSaltBridgeCSVFile(protein_ligand_salt_bridges),
            ProteinLigandWaterBridgeCSVFile(protein_ligand_water_bridges),
            BindingSiteRMSFCSVFile(binding_site_rmsf),
            WatpocketCSVFile(watpocket_csv),
            LigandRotatableBondDihedralsCSVFile(ligand_rotatable_bond_dihedrals),
            LigandRotatableBondDihedralDiagramsCSVFile(ligand_rotatable_bond_dihedral_diagrams),
        ],
    )

    result = node._run(cwd=tmp_path, sysname="sys")

    out_html = node.work_dir / "analysis-report_sys.html"
    assert out_html.exists()
    report = out_html.read_text(encoding="utf-8")
    assert "Amberstudio Analysis Report" in report

    # The target card set: every card is a plot or an embedded image.
    for card_title in (
        "RMSD",
        "RMSD Block Convergence",
        "Binding Site RMSF",
        "Protein-Ligand Interaction Counts",
        "Contact Occupancy",
        "Contact Occupancy Stability",
        "Contact Barcode",
        "Hydrogen-Bond Geometry",
        "WatPocket Water Count",
        "Protein-Ligand Interaction Diagram",
        "Ligand Rotatable-Bond Dihedrals",
    ):
        assert f"<h2>{card_title}</h2>" in report, card_title

    assert "C1-C2-C3-C4" in report
    assert "Normalized density" in report
    assert "data:image/png;base64" in report
    assert "LigNetwork" in report

    # Issue #7's decision, enforced: no table dumps anywhere in the report.
    # The LigNetwork iframe carries its own escaped HTML, so check the
    # document with that srcdoc attribute removed.
    without_iframes = re.sub(r'srcdoc="[^"]*"', "", report)
    assert "<table" not in without_iframes
    assert "datatable" not in without_iframes

    # The plotly bundle is emitted exactly once, by whichever figure renders
    # first -- not hardcoded onto one artifact that may be absent.
    assert without_iframes.count("cdn.plot.ly") == 1

    out_htmls = result.get_as_list("AnalysisReportHTML")
    assert len(out_htmls) == 1
    assert out_htmls[0].filepath == out_html


def test_analysis_html_report_forwards_torsion_bin_width(tmp_path: Path, monkeypatch) -> None:
    require_plotly()
    ligand_rotatable_bond_dihedrals = tmp_path / "ligand-rotatable-bond-dihedrals.csv"
    pd.DataFrame(
        [
            {
                "frame": 0,
                "time_ps": 0.0,
                "bond_index": 0,
                "bond_label": "C2-C3",
                "torsion_label": "C1-C2-C3-C4",
                "atom1_idx": 0,
                "atom2_idx": 1,
                "atom3_idx": 2,
                "atom4_idx": 3,
                "atom1_name": "C1",
                "atom2_name": "C2",
                "atom3_name": "C3",
                "atom4_name": "C4",
                "angle_deg": -60.0,
            }
        ]
    ).to_csv(ligand_rotatable_bond_dihedrals, index=False)

    ligand_rotatable_bond_dihedral_diagrams = tmp_path / "ligand-rotatable-bond-dihedral-diagrams.csv"
    pd.DataFrame(
        [
            {
                "bond_index": 0,
                "bond_label": "C2-C3",
                "torsion_label": "C1-C2-C3-C4",
                "svg": "<svg><text>C1 C2 C3 C4</text></svg>",
            }
        ]
    ).to_csv(ligand_rotatable_bond_dihedral_diagrams, index=False)

    captured: dict[str, float] = {}

    def _fake_torsion_plot(dataframe, *, title: str, bin_width_deg: float = 5.0, bundle=None):
        del dataframe, title, bundle
        captured["bin_width_deg"] = bin_width_deg
        return "<div>plot</div>"

    monkeypatch.setattr(report_analysis, "_torsion_density_plot_html", _fake_torsion_plot)

    node = _make_analysis_report_node(
        tmp_path,
        torsion_bin_width_deg=20.0,
    )
    node.input_artifacts = ArtifactContainer(
        "sys",
        [
            LigandRotatableBondDihedralsCSVFile(ligand_rotatable_bond_dihedrals),
            LigandRotatableBondDihedralDiagramsCSVFile(ligand_rotatable_bond_dihedral_diagrams),
        ],
    )

    node._run(cwd=tmp_path, sysname="sys")

    assert captured["bin_width_deg"] == 20.0


def test_analysis_html_report_is_never_skippable(tmp_path: Path) -> None:
    require_plotly()
    node = _make_analysis_report_node(
        tmp_path,
        skippable=True,
    )

    assert node.skippable is False


def test_analysis_html_report_runs_on_the_partial_inputs_injection_delivers(tmp_path: Path) -> None:
    """The regression guard for the `scope_report_*` production failure.

    ``AnalysisHTMLReport`` used to declare all 19 analysis artifacts as *required*
    inputs, so ``worknodesdecorators.filter_input_artifacts`` raised a ``TypeError``
    before ``_run`` was ever entered.  Two ordinary graphs deliver fewer than 19:
    block summaries only exist when a producer ran with ``block_average=True``
    (``AnalysisSpec.block_average`` defaults to False), and environment gating drops
    protein-requiring producers on a ligand-only binder leg.

    The node failed, emitted no ``AnalysisReportHTML``, and so nothing reached
    ``flow.leaf`` or ``ScopeS3AnalysisBackup`` -- which uploads what its parents
    produced.  This exercises the *public* ``run``, not ``_run``, because the type
    gate lives in the decorator.
    """
    require_plotly()
    ligand_rmsd = tmp_path / "ligand-rmsd.dat"
    ligand_rmsd.write_text("# frame time_ps ligand_rmsd_angstrom\n0 0.0 1.0\n1 2.0 1.5\n", encoding="utf-8")

    protein_rmsd = tmp_path / "protein-rmsd.dat"
    protein_rmsd.write_text("# frame time_ps protein_rmsd_angstrom\n0 0.0 0.8\n1 2.0 1.1\n", encoding="utf-8")

    prolif_csv = tmp_path / "prolif-contacts.csv"
    _write_prolif_contacts_csv(prolif_csv)

    protein_ligand_hbonds = tmp_path / "protein-ligand-hbonds.csv"
    pd.DataFrame(
        [{"frame": 0, "time_ps": 0.0, "donor_idx": 1, "hydrogen_idx": 2, "acceptor_idx": 3, "distance": 2.9}]
    ).to_csv(protein_ligand_hbonds, index=False)

    # Built without the `_make_analysis_report_node` helper: that one pins
    # `logger=False` and a hand-made `work_dir`, both of which the public `run`
    # sets up itself.
    node = AnalysisHTMLReport("scope_report")

    # Exactly what a default injected chain delivers: no block summaries, and none
    # of the three contact types the crash named.
    result = node.run(
        ArtifactContainer(
            "sys",
            [
                LigandRMSDDataFile(ligand_rmsd),
                ProteinRMSDDataFile(protein_rmsd),
                ProLIFContactsCSVFile(prolif_csv),
                ProteinLigandHBondCSVFile(protein_ligand_hbonds),
            ],
        ),
        cwd=tmp_path,
        sysname="sys",
    )

    out_htmls = result.get_as_list("AnalysisReportHTML")
    assert len(out_htmls) == 1
    report = out_htmls[0].filepath.read_text(encoding="utf-8")

    # Every card is still rendered; the ones with no data degrade to a placeholder
    # rather than taking the whole node down.
    for card_title in ("RMSD", "Contact Occupancy", "Contact Occupancy Stability", "Contact Barcode"):
        assert f"<h2>{card_title}</h2>" in report, card_title
    assert "Contact barcode PNG not found." in report
    assert "cdn.plot.ly" in report


def test_analysis_html_report_still_fails_when_nothing_usable_arrives(tmp_path: Path) -> None:
    """Relaxing the input contract must not make the node silently vacuous.

    ``need_all_input_artifacts=False`` lets partial inputs through; ``_run`` is
    what still refuses to write an all-placeholder report from no data at all.
    """
    require_plotly()
    node = _make_analysis_report_node(tmp_path)
    node.input_artifacts = ArtifactContainer("sys", [])

    with pytest.raises(ValueError, match="did not receive any supported analysis artifacts"):
        node._run(cwd=tmp_path, sysname="sys")


# --------------------------------------------------------------- scope manifest


def _manifest_entries(node, sysname: str) -> dict[str, dict]:
    """Return ``{relative path: entry}`` from the manifest ``node`` just wrote."""
    document = read_manifest(node.work_dir / manifest_name(sysname, node.id))
    assert document["worknode"] == node.id
    assert document["sysname"] == sysname
    return {str(entry["path"]): entry for entry in document["files"]}


def _touch(directory: Path, artifact_type, text: str = "x\n") -> Path:
    """Create an empty-but-present output file named as ``artifact_type`` expects."""
    path = directory / f"{artifact_type.prefix}{artifact_type.suffix}"
    path.write_text(text, encoding="utf-8")
    return path


def test_protein_ligand_contacts_manifest_lists_every_file_it_wrote(tmp_path: Path) -> None:
    """Every analysis node describes its own outputs, or the contract has a hole.

    The manifest is what lets a consumer outside the running pipeline -- a
    notebook, an S3 prefix, someone without amberscope installed -- know that
    ``prolif-contacts.csv`` is a four-level wide matrix rather than guess it
    from the suffix.
    """
    require_prolif()
    node = _make_contacts_node(tmp_path)
    out_csv = _touch(node.work_dir, ProLIFContactsCSVFile)
    out_html = _touch(node.work_dir, ProLIFLigNetworkHTML, "<html></html>\n")

    container = node.fill_output_artifacts("sys", out_csv=out_csv, out_html=out_html)

    entries = _manifest_entries(node, "sys")
    assert set(entries) == {out_csv.name, out_html.name}
    # The dialect comes from SCHEMAS, which is the whole point: a reader never
    # has to sniff the suffix.
    assert entries[out_csv.name]["dialect"] == "prolif-wide"
    assert entries[out_html.name]["content_type"] == "text/html"

    # The manifest is written beside the outputs but is deliberately NOT an
    # output artifact -- see ScopeS3AnalysisBackup._sibling_manifests.
    assert "ScopeAnalysisManifestJSON" not in container.keys()
    manifest_path = node.work_dir / manifest_name("sys", node.id)
    assert manifest_path.is_file()
    # The manifest never describes itself.
    assert manifest_name("sys", node.id) not in entries


def test_salt_bridge_manifest_lists_its_csv_with_declared_columns(tmp_path: Path) -> None:
    node = _make_salt_bridge_node(tmp_path)
    out_csv = _touch(node.work_dir, ProteinLigandSaltBridgeCSVFile)

    node.fill_output_artifacts("sys", out_csv=out_csv)

    entry = _manifest_entries(node, "sys")[out_csv.name]
    assert entry["row_scope"] == "event"
    assert {"frame", "time_ps"}.issubset({column["name"] for column in entry["columns"]})
    # Counts are the only thing an event table contributes as a trial metric.
    assert [metric["name"] for metric in entry["metrics"]] == [f"{ProteinLigandSaltBridgeCSVFile.prefix}:count"]


def test_water_bridge_manifest_lists_its_csv(tmp_path: Path) -> None:
    node = _make_water_bridge_node(tmp_path)
    out_csv = _touch(node.work_dir, ProteinLigandWaterBridgeCSVFile)

    node.fill_output_artifacts("sys", out_csv=out_csv)

    assert set(_manifest_entries(node, "sys")) == {out_csv.name}


def test_dihedrals_manifest_lists_both_csvs(tmp_path: Path) -> None:
    node = _make_rotatable_bond_node(tmp_path)
    out_csv = _touch(node.work_dir, LigandRotatableBondDihedralsCSVFile)
    out_diagram_csv = _touch(node.work_dir, LigandRotatableBondDihedralDiagramsCSVFile)

    node.fill_output_artifacts("sys", out_csv=out_csv, out_diagram_csv=out_diagram_csv)

    entries = _manifest_entries(node, "sys")
    assert set(entries) == {out_csv.name, out_diagram_csv.name}
    # Torsions declare no trial metric on purpose; the manifest says so rather
    # than leaving a consumer to infer it.
    assert entries[out_csv.name]["metrics"] == []


def test_contact_frequency_summary_manifest_covers_the_optional_block_csv(tmp_path: Path) -> None:
    """The manifest describes what was *actually* emitted, not what could be.

    ``ContactFrequencyBlockSummaryCSVFile`` only exists when
    ``block_average=True``, so a manifest that listed it unconditionally would
    promise a file that is not there.
    """
    (tmp_path / "plain").mkdir()
    (tmp_path / "blocked").mkdir()

    plain = _make_contact_summary_node(tmp_path / "plain")
    plain_csv = _touch(plain.work_dir, ContactFrequencySummaryCSVFile)
    plain.fill_output_artifacts("sys", out_csv=plain_csv, out_block_csv=None)
    assert set(_manifest_entries(plain, "sys")) == {plain_csv.name}

    blocked = _make_contact_summary_node(tmp_path / "blocked", block_average=True, n_blocks=2)
    blocked_csv = _touch(blocked.work_dir, ContactFrequencySummaryCSVFile)
    block_csv = _touch(blocked.work_dir, ContactFrequencyBlockSummaryCSVFile)
    blocked.fill_output_artifacts("sys", out_csv=blocked_csv, out_block_csv=block_csv)
    assert set(_manifest_entries(blocked, "sys")) == {blocked_csv.name, block_csv.name}


def test_contact_barcode_manifest_describes_the_png_as_opaque(tmp_path: Path) -> None:
    """An opaque output is described, never converted."""
    node = _make_contact_barcode_node(tmp_path)
    out_png = _touch(node.work_dir, ContactBarcodePlotPNG)

    node.fill_output_artifacts("sys", out_png=out_png)

    entry = _manifest_entries(node, "sys")[out_png.name]
    assert entry["row_scope"] == "opaque"
    assert entry["content_type"] == "image/png"
    assert entry["columns"] == [] and entry["metrics"] == []


def test_a_skipped_node_still_ends_up_with_a_valid_manifest(tmp_path: Path) -> None:
    """The manifest is derived, so requiring it would make a node unskippable.

    ``_try_and_skip`` calls ``fill_output_artifacts`` and treats
    ``FileNotFoundError``/``ValueError`` as "cannot skip". If the manifest were
    treated as an input that has to pre-exist, every completed node would re-run
    once, and a node whose real work is a multi-hour trajectory scan would do it
    twice.
    """
    node = _make_salt_bridge_node(tmp_path)
    node.skippable = True
    out_csv = _touch(node.work_dir, ProteinLigandSaltBridgeCSVFile)
    manifest_path = node.work_dir / manifest_name("sys", node.id)
    assert not manifest_path.exists()

    assert node._try_and_skip("sys", out_csv=out_csv) is True

    assert manifest_path.exists()
    assert set(_manifest_entries(node, "sys")) == {out_csv.name}
    assert "ScopeAnalysisManifestJSON" not in node.output_artifacts.keys()


def test_two_sibling_nodes_write_two_distinct_manifest_filenames(tmp_path: Path) -> None:
    """``node_id`` in the filename is load-bearing, not decorative.

    Every analysis node emits a manifest and they all flow to ``flow.leaf``,
    where ``WorkNodeDummy`` copies each input artifact into one directory. A
    bare ``scope-manifest_<sysname>.json`` would have the ~8 nodes of a system
    silently overwriting one another.
    """
    work_dir = tmp_path / "work"
    work_dir.mkdir()
    out_csv = _touch(work_dir, ProteinLigandSaltBridgeCSVFile)

    names = set()
    for wnid in ("scope_salt_bridges_t1_first", "scope_salt_bridges_t1_last"):
        node = ProteinLigandSaltBridgeAnalysis(wnid, logger=False)
        node.work_dir = work_dir
        node.fill_output_artifacts("sys", out_csv=out_csv)
        names.add(manifest_name("sys", node.id))

    assert names == {
        "scope-manifest_sys_scope_salt_bridges_t1_first.json",
        "scope-manifest_sys_scope_salt_bridges_t1_last.json",
    }
    assert all((work_dir / name).exists() for name in names)


# ---------------------------------------------------------------- analysis labels


#: Every ligand-scoped node, with the artifact classes its ``_run`` writes.
#:
#: ``ContactFrequencySummary`` and ``ContactBarcodePlot`` are in here because they
#: are ``@derives_from(_contacts)`` and inherit its ligand scope: if contacts runs
#: once per ligand, so do they, and two unlabeled summaries would collide.
LABELED_NODES = (
    (ProteinLigandContacts, (ProLIFContactsCSVFile, ProLIFLigNetworkHTML)),
    (ProteinLigandSaltBridgeAnalysis, (ProteinLigandSaltBridgeCSVFile,)),
    (ProteinLigandWaterBridgeAnalysis, (ProteinLigandWaterBridgeCSVFile,)),
    (
        LigandRotatableBondDihedrals,
        (LigandRotatableBondDihedralsCSVFile, LigandRotatableBondDihedralDiagramsCSVFile),
    ),
    (ContactFrequencySummary, (ContactFrequencySummaryCSVFile, ContactFrequencyBlockSummaryCSVFile)),
    (ContactBarcodePlot, (ContactBarcodePlotPNG,)),
)


@pytest.mark.parametrize("node_cls", [entry[0] for entry in LABELED_NODES], ids=lambda cls: cls.__name__)
def test_every_ligand_scoped_node_accepts_an_analysis_label(node_cls: type) -> None:
    """A missed ``__init__`` would silently set the label as a stray attribute.

    ``BaseWorkNode`` assigns unknown kwargs as attributes, so a node that never
    declared ``analysis_label`` would still *appear* to take one -- and then write
    unlabeled files. Constructing each node and reading the validated value back is
    what distinguishes "declared" from "swallowed".
    """
    if node_cls in (LigandRotatableBondDihedrals,):
        pytest.importorskip("rdkit")
    if node_cls is ProteinLigandContacts:
        require_prolif()
    if node_cls is ContactBarcodePlot:
        require_matplotlib()

    assert node_cls("labeled", logger=False, analysis_label="lig1").analysis_label == "lig1"
    assert node_cls("unlabeled", logger=False).analysis_label is None

    with pytest.raises(ValueError, match="alphanumerics and"):
        node_cls("bad", logger=False, analysis_label="a b")
    # An underscore truncates on read-back, so it is rejected at construction too.
    with pytest.raises(ValueError, match="alphanumerics and"):
        node_cls("bad", logger=False, analysis_label="lig_1")


@pytest.mark.parametrize(
    "module_name",
    [
        "amberscope.worknodes.analysis.prolifcontacts",
        "amberscope.worknodes.analysis.bridges",
        "amberscope.worknodes.analysis.dihedrals",
        "amberscope.worknodes.analysis.contactsummary",
    ],
)
def test_ligand_scoped_modules_build_output_paths_through_the_label_helper(module_name: str) -> None:
    """No output path in a ligand-scoped module may bypass ``labeled_output_path``.

    The Phase-2 failure mode is not a wrong label, it is a *missed* path site: one
    ``self.work_dir / f"{Cls.prefix}{Cls.suffix}"`` left behind writes an unlabeled
    file that the second ligand then overwrites. Reading the source is the only
    check that covers the nodes whose ``_run`` needs ProLIF/RDKit/matplotlib to
    execute at all.
    """
    module_file = import_module(module_name).__file__
    assert module_file is not None
    source = Path(module_file).read_text(encoding="utf-8")
    bare = re.findall(r"work_dir\s*/\s*f\"\{[A-Za-z]\w*\.prefix\}\{[A-Za-z]\w*\.suffix\}\"", source)
    assert not bare, f"{module_name} builds output paths without a label: {bare}"


def test_labeled_contact_frequency_summary_writes_labeled_csvs(tmp_path: Path) -> None:
    in_csv = tmp_path / "prolif-contacts.csv"
    _write_prolif_contacts_csv(in_csv)

    node = _make_contact_summary_node(
        tmp_path, min_occupancy=0.0, block_average=True, n_blocks=3, analysis_label="lig1"
    )
    node.input_artifacts = ArtifactContainer("sys", [ProLIFContactsCSVFile(in_csv)])

    result = node._run(cwd=tmp_path, sysname="sys")

    assert (node.work_dir / "contact-frequency-summary@lig1.csv").exists()
    assert (node.work_dir / "contact-frequency-block-summary@lig1.csv").exists()
    assert not (node.work_dir / "contact-frequency-summary.csv").exists()
    assert result.get_as_list("ContactFrequencySummaryCSVFile")[0].filepath.name == "contact-frequency-summary@lig1.csv"


def test_two_labeled_contact_summaries_share_a_work_dir(tmp_path: Path) -> None:
    """The motivating scenario for the derived nodes: one dir, two ligands."""
    in_csv = tmp_path / "prolif-contacts.csv"
    _write_prolif_contacts_csv(in_csv)
    work_dir = tmp_path / "work"

    written = []
    for label in ("lig1", "lig2"):
        node = ContactFrequencySummary(f"contact_frequency_summary_{label}", logger=False, analysis_label=label)
        node.work_dir = work_dir
        node.work_dir.mkdir(exist_ok=True)
        node.input_artifacts = ArtifactContainer("sys", [ProLIFContactsCSVFile(in_csv)])
        written.append(node._run(cwd=tmp_path, sysname="sys").get_as_list("ContactFrequencySummaryCSVFile")[0].filepath)

    assert sorted(path.name for path in written) == [
        "contact-frequency-summary@lig1.csv",
        "contact-frequency-summary@lig2.csv",
    ]
    assert all(path.exists() for path in written)
