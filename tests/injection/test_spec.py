"""``AnalysisSpec`` composition and preset tests."""

from __future__ import annotations

import pytest

from amberscope.injection import AnalysisSpec
from amberscope.injection.selectors import TargetNode
from amberstudio.worknodes import WorkNodeDummy
from amberstudio.worknodes.analysis.rmsd import LigandRMSD


def _target() -> TargetNode:
    return TargetNode(node=WorkNodeDummy(wnid="root_x"), kind="md", env="complex", trial=1)


def test_presets_have_the_documented_node_counts() -> None:
    assert len(AnalysisSpec.rmsd().factories) == 3
    assert len(AnalysisSpec.rmsf().factories) == 1
    assert len(AnalysisSpec.hbonds().factories) == 1
    assert len(AnalysisSpec.contacts().factories) == 1
    assert len(AnalysisSpec.bridges().factories) == 2
    assert len(AnalysisSpec.dihedrals().factories) == 1
    assert len(AnalysisSpec.default().factories) == 5


def test_report_preset_only_contributes_a_terminal_node() -> None:
    spec = AnalysisSpec.report()
    assert spec.factories == ()
    assert len(spec.terminal_factories) == 1
    # Deliberately excluded from the lean default.
    assert AnalysisSpec.default().terminal_factories == ()


def test_or_merges_factories_without_duplicates() -> None:
    merged = AnalysisSpec.rmsd() | AnalysisSpec.rmsd() | AnalysisSpec.hbonds()
    assert len(merged.factories) == 4
    assert len(merged) == 4


def test_or_keeps_the_left_hand_parameters() -> None:
    left = AnalysisSpec.rmsd(ligand_selection="resname UNL")
    right = AnalysisSpec.hbonds(ligand_selection="resname LIG")
    merged = left | right
    assert merged.ligand_selection == "resname UNL"


def test_or_rejects_a_non_spec() -> None:
    with pytest.raises(TypeError, match="AnalysisSpec"):
        AnalysisSpec.rmsd() | "nope"  # type: ignore[operator]


def test_spec_validates_its_parameters() -> None:
    with pytest.raises(ValueError, match="block_confidence_level"):
        AnalysisSpec(block_confidence_level=1.0)
    with pytest.raises(ValueError, match="contacts_step"):
        AnalysisSpec(contacts_step=0)
    with pytest.raises(ValueError, match="contacts_min_occupancy"):
        AnalysisSpec(contacts_min_occupancy=1.5)


def test_bound_factories_match_the_documented_two_argument_signature() -> None:
    spec = AnalysisSpec.rmsd(ligand_selection="resname UNL")
    bound = spec.bound_factories()
    assert len(bound) == 3

    node = bound[0]("my_ligand_rmsd", _target())
    assert isinstance(node, LigandRMSD)
    assert node.id == "my_ligand_rmsd"
    assert node.selection == "resname UNL"  # BaseMaskedRMSD stores it as `selection`


def test_spec_is_frozen() -> None:
    spec = AnalysisSpec.rmsd()
    with pytest.raises(Exception):
        spec.ligand_selection = "resname UNL"  # type: ignore[misc]


def test_bound_terminal_factories_match_the_documented_two_argument_signature() -> None:
    from tests._workspace_harness import require_plotly

    require_plotly()
    from amberscope.worknodes.analysis.report import AnalysisHTMLReport

    spec = AnalysisSpec.report()
    bound_terminal = spec.bound_terminal_factories()
    assert len(bound_terminal) == 1
    assert spec.bound_factories() == ()

    node = bound_terminal[0]("my_report", _target())
    assert isinstance(node, AnalysisHTMLReport)
    assert node.id == "my_report"
