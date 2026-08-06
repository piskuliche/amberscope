"""``AnalysisSpec`` composition and preset tests."""

from __future__ import annotations

import pytest

from amberscope.injection import (
    AnalysisSpec,
    derived_parent,
    derives_from,
    factory_requirements,
    missing_capabilities,
    requires,
)
from amberscope.injection.selectors import ENV_CAPABILITIES, TargetNode
from amberstudio.worknodes import WorkNodeDummy
from amberstudio.worknodes.analysis.rmsd import LigandRMSD


def _target() -> TargetNode:
    return TargetNode(node=WorkNodeDummy(wnid="root_x"), kind="md", env="complex", trial=1)


def test_presets_have_the_documented_node_counts() -> None:
    assert len(AnalysisSpec.rmsd().factories) == 3
    assert len(AnalysisSpec.ligand_rmsd().factories) == 1
    assert len(AnalysisSpec.protein_rmsd().factories) == 1
    assert len(AnalysisSpec.binding_site_rmsd().factories) == 1
    assert len(AnalysisSpec.rmsf().factories) == 1
    assert len(AnalysisSpec.hbonds().factories) == 1
    assert len(AnalysisSpec.contacts().factories) == 1
    assert len(AnalysisSpec.bridges().factories) == 2
    assert len(AnalysisSpec.dihedrals().factories) == 1
    assert len(AnalysisSpec.default().factories) == 5

    # Both contact presets carry the second level that feeds the report's three
    # contact cards and the S3 uploader.
    assert len(AnalysisSpec.contacts().derived_factories) == 2
    assert len(AnalysisSpec.default().derived_factories) == 2
    assert len(AnalysisSpec.contacts()) == 3
    assert len(AnalysisSpec.default()) == 7
    assert len(AnalysisSpec.rmsd().derived_factories) == 0


def test_granular_rmsd_presets_build_the_documented_node_type() -> None:
    from amberstudio.worknodes.analysis.rmsd import BindingSiteRMSD, ProteinRMSD

    ligand_node = AnalysisSpec.ligand_rmsd().bound_factories()[0]("lr", _target())
    assert isinstance(ligand_node, LigandRMSD)

    protein_node = AnalysisSpec.protein_rmsd().bound_factories()[0]("pr", _target())
    assert isinstance(protein_node, ProteinRMSD)

    site_node = AnalysisSpec.binding_site_rmsd().bound_factories()[0]("sr", _target())
    assert isinstance(site_node, BindingSiteRMSD)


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


# --------------------------------------------------------------- capability model


#: Every documented factory (see the plan's Item 1 table), keyed by name, with the
#: preset used to reach it and its documented `requires` set.
_FACTORY_REQUIREMENTS = {
    "_ligand_rmsd": (AnalysisSpec.ligand_rmsd().factories, frozenset({"ligand"})),
    "_dihedrals": (AnalysisSpec.dihedrals().factories, frozenset({"ligand"})),
    "_protein_rmsd": (AnalysisSpec.protein_rmsd().factories, frozenset({"protein"})),
    "_binding_site_rmsd": (AnalysisSpec.binding_site_rmsd().factories, frozenset({"protein", "ligand"})),
    "_binding_site_rmsf": (AnalysisSpec.rmsf().factories, frozenset({"protein", "ligand"})),
    "_hbonds": (AnalysisSpec.hbonds().factories, frozenset({"protein", "ligand"})),
    "_contacts": (AnalysisSpec.contacts().factories, frozenset({"protein", "ligand"})),
    "_contact_frequency": ((AnalysisSpec.contacts().derived_factories[0],), frozenset({"protein", "ligand"})),
    "_contact_barcode": ((AnalysisSpec.contacts().derived_factories[1],), frozenset({"protein", "ligand"})),
    "_salt_bridges": ((AnalysisSpec.bridges().factories[0],), frozenset({"protein", "ligand"})),
    "_water_bridges": ((AnalysisSpec.bridges().factories[1],), frozenset({"protein", "ligand", "water"})),
    "_report": (AnalysisSpec.report().terminal_factories, frozenset({"protein", "ligand"})),
}


@pytest.mark.parametrize("name", sorted(_FACTORY_REQUIREMENTS))
def test_every_factory_is_marked_with_its_documented_requirements(name: str) -> None:
    factories, expected = _FACTORY_REQUIREMENTS[name]
    assert len(factories) == 1
    assert factory_requirements(factories[0]) == expected


def test_env_capabilities_cover_the_three_known_environments() -> None:
    assert ENV_CAPABILITIES["complex"] == frozenset({"protein", "ligand", "water"})
    assert ENV_CAPABILITIES["binder"] == frozenset({"ligand", "water"})
    assert ENV_CAPABILITIES["target"] == frozenset({"protein", "water"})


def test_missing_capabilities_reports_the_gap() -> None:
    factory = AnalysisSpec.protein_rmsd().factories[0]
    assert missing_capabilities(factory, "complex") == frozenset()
    assert missing_capabilities(factory, "binder") == frozenset({"protein"})


def test_missing_capabilities_is_a_passthrough_for_none_and_unknown_env() -> None:
    factory = AnalysisSpec.protein_rmsd().factories[0]
    assert missing_capabilities(factory, None) == frozenset()
    assert missing_capabilities(factory, "some-future-env") == frozenset()


def test_unmarked_factory_is_always_compatible() -> None:
    def _unmarked(spec: AnalysisSpec, wnid: str, target: TargetNode) -> LigandRMSD:
        del spec, target
        return LigandRMSD(wnid=wnid)

    assert factory_requirements(_unmarked) == frozenset()
    for env in (*ENV_CAPABILITIES, None, "unknown"):
        assert missing_capabilities(_unmarked, env) == frozenset()


def test_requires_returns_the_same_factory_object() -> None:
    def _factory(spec: AnalysisSpec, wnid: str, target: TargetNode) -> LigandRMSD:
        del spec, target
        return LigandRMSD(wnid=wnid)

    decorated = requires("ligand")(_factory)
    assert decorated is _factory
    assert factory_requirements(decorated) == frozenset({"ligand"})


def test_requires_preserves_identity_for_or_dedup() -> None:
    """`AnalysisSpec.__or__` de-duplicates by factory identity, not equality.

    A `requires`-marked factory is returned unwrapped, so merging a spec with
    itself must still collapse to one factory -- exactly as it did before any
    factory carried a `requires` marker.
    """
    merged = AnalysisSpec.protein_rmsd() | AnalysisSpec.protein_rmsd()
    assert len(merged.factories) == 1
    assert factory_requirements(merged.factories[0]) == frozenset({"protein"})


# ------------------------------------------------------------ derived factories


def test_derives_from_returns_the_same_factory_object_and_records_its_parent() -> None:
    """Same unwrapped-marker contract as `requires`, for the same two reasons.

    `AnalysisSpec.__or__` de-duplicates by identity and module-level factories
    pickle by reference, so wrapping would break both spec composition and
    pipeline checkpointing.
    """

    def _parent(spec: AnalysisSpec, wnid: str, target: TargetNode) -> LigandRMSD:
        del spec, target
        return LigandRMSD(wnid=wnid)

    def _child(spec: AnalysisSpec, wnid: str, target: TargetNode) -> LigandRMSD:
        del spec, target
        return LigandRMSD(wnid=wnid)

    decorated = derives_from(_parent)(_child)
    assert decorated is _child
    assert derived_parent(decorated) is _parent
    assert derived_parent(_parent) is None


def test_derived_factories_merge_with_or_and_dedup_by_identity() -> None:
    merged = AnalysisSpec.contacts() | AnalysisSpec.contacts()
    assert len(merged.factories) == 1
    assert len(merged.derived_factories) == 2

    # Merging with an unrelated preset keeps the parent alongside the children, so
    # `__post_init__`'s parent check still passes.
    combined = AnalysisSpec.rmsd() | AnalysisSpec.contacts()
    assert len(combined.derived_factories) == 2
    assert all(derived_parent(f) in combined.factories for f in combined.derived_factories)


def test_derived_factories_for_gates_in_lockstep_with_the_parent() -> None:
    spec = AnalysisSpec.default()

    kept, skipped = spec.derived_factories_for("complex")
    assert len(kept) == 2
    assert skipped == ()

    kept, skipped = spec.derived_factories_for("binder")
    assert kept == ()
    assert len(skipped) == 2
    for _factory, missing in skipped:
        assert "protein" in missing


def test_bound_derived_factories_match_the_documented_two_argument_signature() -> None:
    from tests._workspace_harness import require_matplotlib, require_prolif

    require_prolif()
    require_matplotlib()
    from amberscope.worknodes.analysis.contactsummary import ContactBarcodePlot, ContactFrequencySummary

    bound = AnalysisSpec.contacts().bound_derived_factories()
    assert len(bound) == 2

    summary = bound[0]("my_contact_frequency", _target())
    barcode = bound[1]("my_contact_barcode", _target())
    assert isinstance(summary, ContactFrequencySummary)
    assert isinstance(barcode, ContactBarcodePlot)
    assert summary.id == "my_contact_frequency"
    assert barcode.id == "my_contact_barcode"


def test_derived_factories_forward_the_shared_contact_and_block_knobs() -> None:
    from tests._workspace_harness import require_matplotlib, require_prolif

    require_prolif()
    require_matplotlib()

    spec = AnalysisSpec.contacts(
        contacts_min_occupancy=0.42,
        contacts_barcode_top_n=7,
        block_average=True,
        block_n_blocks=4,
    )
    summary, barcode = (f(spec, "wnid", _target()) for f in spec.derived_factories)

    assert summary.min_occupancy == 0.42
    assert summary.block_average is True
    assert summary.n_blocks == 4
    assert barcode.min_occupancy == 0.42
    assert barcode.top_n == 7


def test_contacts_barcode_top_n_is_validated() -> None:
    with pytest.raises(ValueError, match="contacts_barcode_top_n"):
        AnalysisSpec(contacts_barcode_top_n=0)


class TestFactoriesFor:
    """`AnalysisSpec.factories_for` / `.terminal_factories_for` env gating."""

    def test_complex_env_keeps_every_default_factory(self) -> None:
        kept, skipped = AnalysisSpec.default().factories_for("complex")
        assert len(kept) == 5
        assert skipped == ()

    def test_binder_env_keeps_only_ligand_rmsd(self) -> None:
        spec = AnalysisSpec.default()
        kept, skipped = spec.factories_for("binder")
        assert kept == (spec.factories[0],)  # `_ligand_rmsd` is first in `.default()`
        assert len(skipped) == 4
        for _factory, missing in skipped:
            assert "protein" in missing

    def test_target_env_keeps_only_protein_rmsd(self) -> None:
        spec = AnalysisSpec.default()
        kept, skipped = spec.factories_for("target")
        assert kept == (spec.factories[1],)  # `_protein_rmsd` is second in `.default()`
        assert len(skipped) == 4
        for _factory, missing in skipped:
            assert "ligand" in missing

    def test_env_none_is_a_passthrough(self) -> None:
        spec = AnalysisSpec.default()
        kept, skipped = spec.factories_for(None)
        assert kept == spec.factories
        assert skipped == ()

    def test_unknown_env_is_a_passthrough(self) -> None:
        spec = AnalysisSpec.default()
        kept, skipped = spec.factories_for("some-future-env")
        assert kept == spec.factories
        assert skipped == ()

    def test_fully_gated_spec_keeps_nothing(self) -> None:
        # `binding_site_rmsd` needs both protein and ligand; `target` has no ligand.
        kept, skipped = AnalysisSpec.binding_site_rmsd().factories_for("target")
        assert kept == ()
        assert len(skipped) == 1

    def test_terminal_factories_for_gates_the_report_preset(self) -> None:
        kept, skipped = AnalysisSpec.report().terminal_factories_for("binder")
        assert kept == ()
        assert len(skipped) == 1
        assert skipped[0][1] == frozenset({"protein"})

    def test_terminal_factories_for_keeps_report_in_complex(self) -> None:
        kept, skipped = AnalysisSpec.report().terminal_factories_for("complex")
        assert len(kept) == 1
        assert skipped == ()
