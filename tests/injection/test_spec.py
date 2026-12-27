"""``AnalysisSpec`` composition and preset tests."""

from __future__ import annotations

from dataclasses import replace

import pytest

from amberscope.injection import (
    AnalysisSpec,
    LigandTarget,
    derived_parent,
    derives_from,
    factory_requirements,
    is_per_ligand,
    missing_capabilities,
    per_ligand,
    requires,
)
from amberscope.injection import spec as spec_module
from amberscope.injection.selectors import ENV_CAPABILITIES, TargetNode
from amberstudio.worknodes import WorkNodeDummy
from amberstudio.worknodes.analysis.rmsd import LigandRMSD


def _target() -> TargetNode:
    return TargetNode(node=WorkNodeDummy(wnid="root_x"), kind="md", env="complex", trial=1)


def test_presets_have_the_documented_node_counts() -> None:
    assert len(AnalysisSpec.rmsd().factories) == 4
    assert len(AnalysisSpec.ligand_rmsd().factories) == 1
    assert len(AnalysisSpec.protein_rmsd().factories) == 1
    assert len(AnalysisSpec.binding_site_rmsd().factories) == 1
    assert len(AnalysisSpec.rmsf().factories) == 1
    assert len(AnalysisSpec.hbonds().factories) == 1
    assert len(AnalysisSpec.contacts().factories) == 1
    assert len(AnalysisSpec.bridges().factories) == 2
    assert len(AnalysisSpec.dihedrals().factories) == 1
    assert len(AnalysisSpec.default().factories) == 6

    # Both contact presets carry the second level that feeds the report's three
    # contact cards and the S3 uploader.
    assert len(AnalysisSpec.contacts().derived_factories) == 2
    assert len(AnalysisSpec.default().derived_factories) == 2
    assert len(AnalysisSpec.contacts()) == 3
    assert len(AnalysisSpec.default()) == 8
    assert len(AnalysisSpec.rmsd().derived_factories) == 0


def test_granular_rmsd_presets_build_the_documented_node_type() -> None:
    from amberstudio.worknodes.analysis.rmsd import BindingSiteRMSD, ProteinRMSD

    ligand_node = AnalysisSpec.ligand_rmsd().bound_factories()[0]("lr", _target())
    assert isinstance(ligand_node, LigandRMSD)

    protein_node = AnalysisSpec.protein_rmsd().bound_factories()[0]("pr", _target())
    assert isinstance(protein_node, ProteinRMSD)

    site_node = AnalysisSpec.binding_site_rmsd().bound_factories()[0]("sr", _target())
    assert isinstance(site_node, BindingSiteRMSD)


def test_ligand_pose_rmsd_factory_fits_on_the_protein_and_reads_ligand_heavy_atoms() -> None:
    from amberscope.worknodes.analysis.poses import ScopeLigandPoseRMSD

    spec = AnalysisSpec.rmsd()
    assert spec.factories[1] is spec_module._ligand_pose_rmsd  # second in `.rmsd()`
    node = spec_module._ligand_pose_rmsd(spec, "pose", _target())
    assert isinstance(node, ScopeLigandPoseRMSD)
    assert node.id == "pose"
    assert node.selection == "(resname LIG) and not name H*"
    assert node.fit_selection == spec.protein_rmsd_mask


def test_report_preset_only_contributes_a_terminal_node() -> None:
    spec = AnalysisSpec.report()
    assert spec.factories == ()
    assert len(spec.terminal_factories) == 1
    # Deliberately excluded from the lean default.
    assert AnalysisSpec.default().terminal_factories == ()


def test_or_merges_factories_without_duplicates() -> None:
    merged = AnalysisSpec.rmsd() | AnalysisSpec.rmsd() | AnalysisSpec.hbonds()
    assert len(merged.factories) == 5  # four RMSD factories + hbonds
    assert len(merged) == 5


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


def test_default_selections_are_heavy_atoms_of_whole_residues() -> None:
    """The ligand RMSD skips hydrogens; the binding site is whole residues, not stray atoms."""
    spec = AnalysisSpec()
    assert spec.effective_binding_site_selection == "(byres (protein and around 5 (resname LIG))) and not name H*"
    ligand, _, _, site = (
        bound(f"node{index}", _target()) for index, bound in enumerate(AnalysisSpec.rmsd().bound_factories())
    )
    assert ligand.selection == "(resname LIG) and not name H*"
    assert ligand.fit_selection is None
    assert site.selection == spec.effective_binding_site_selection


def test_contacts_are_analysed_on_every_frame_by_default() -> None:
    """An occupancy needs frames; a stride tuned for long trajectories leaves short ones with one."""
    assert AnalysisSpec().contacts_step == 1


def test_bound_factories_match_the_documented_two_argument_signature() -> None:
    spec = AnalysisSpec.rmsd(ligand_selection="resname UNL")
    bound = spec.bound_factories()
    assert len(bound) == 4

    node = bound[0]("my_ligand_rmsd", _target())
    assert isinstance(node, LigandRMSD)
    assert node.id == "my_ligand_rmsd"
    assert node.selection == "(resname UNL) and not name H*"  # BaseMaskedRMSD stores it as `selection`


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
    "_ligand_pose_rmsd": ((spec_module._ligand_pose_rmsd,), frozenset({"protein", "ligand"})),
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


def test_env_capabilities_cover_the_four_known_environments() -> None:
    assert ENV_CAPABILITIES["complex"] == frozenset({"protein", "ligand", "water"})
    assert ENV_CAPABILITIES["binder"] == frozenset({"ligand", "water"})
    assert ENV_CAPABILITIES["target"] == frozenset({"protein", "water"})
    assert ENV_CAPABILITIES["vacuum"] == frozenset({"ligand"})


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
        assert len(kept) == 6
        assert skipped == ()

    def test_binder_env_keeps_only_ligand_rmsd(self) -> None:
        spec = AnalysisSpec.default()
        kept, skipped = spec.factories_for("binder")
        assert kept == (spec_module._ligand_rmsd,)
        assert spec.factories[0] is spec_module._ligand_rmsd  # first in `.default()`
        # Pose RMSD, protein RMSD, binding-site RMSD, contacts, hbonds.
        assert len(skipped) == 5
        for _factory, missing in skipped:
            assert "protein" in missing

    def test_target_env_keeps_only_protein_rmsd(self) -> None:
        spec = AnalysisSpec.default()
        kept, skipped = spec.factories_for("target")
        assert kept == (spec_module._protein_rmsd,)
        assert spec.factories[2] is spec_module._protein_rmsd  # third in `.default()`
        # Ligand RMSD, pose RMSD, binding-site RMSD, contacts, hbonds.
        assert len(skipped) == 5
        for _factory, missing in skipped:
            assert "ligand" in missing

    def test_complex_env_keeps_the_ligand_pose_rmsd(self) -> None:
        kept, _skipped = AnalysisSpec.rmsd().factories_for("complex")
        assert spec_module._ligand_pose_rmsd in kept

    def test_binder_env_drops_the_ligand_pose_rmsd(self) -> None:
        kept, skipped = AnalysisSpec.rmsd().factories_for("binder")
        assert spec_module._ligand_pose_rmsd not in kept
        assert (spec_module._ligand_pose_rmsd, frozenset({"protein"})) in skipped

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


# ------------------------------------------------------------------- ligand scope


def test_per_ligand_marks_the_factory_object_itself() -> None:
    """Like every other marker: an attribute, not a wrapper.

    ``__or__`` de-duplicates factories by identity and module-level factories pickle
    by reference, so a wrapping decorator would break spec composition and
    checkpointing at once.
    """

    def _example(spec, wnid, target): ...

    assert per_ligand(_example) is _example
    assert is_per_ligand(_example)


def test_a_derived_factory_inherits_its_parents_ligand_scope() -> None:
    """Only the chain head is marked; children follow.

    If ``_contacts`` runs per ligand then its frequency table and barcode must too --
    otherwise both ligands get one summary of whichever contacts table arrived.
    """
    assert is_per_ligand(spec_module._contacts)
    assert is_per_ligand(spec_module._contact_frequency)
    assert is_per_ligand(spec_module._contact_barcode)
    assert not getattr(spec_module._contact_frequency, "per_ligand", False), "the child is not marked directly"


@pytest.mark.parametrize(
    "factory_name",
    [
        "_ligand_rmsd",
        "_ligand_pose_rmsd",
        "_binding_site_rmsd",
        "_binding_site_rmsf",
        "_hbonds",
        "_contacts",
        "_salt_bridges",
        "_water_bridges",
        "_dihedrals",
    ],
)
def test_every_ligand_reading_factory_is_ligand_scoped(factory_name: str) -> None:
    """A factory that reads the ligand selection describes one ligand, so it must
    be built once per ligand. Missing the marker on one silently gives both ligands
    a single shared node built with the first ligand's selection."""
    assert is_per_ligand(getattr(spec_module, factory_name))


def test_system_scoped_factories_are_not_ligand_scoped() -> None:
    """``_protein_rmsd`` describes the protein; the REM family describes the ladder."""
    assert not is_per_ligand(spec_module._protein_rmsd)
    assert not is_per_ligand(spec_module._rem_replay)


def test_effective_selections_fall_back_to_the_shared_ones() -> None:
    """No ligand bound: the spec behaves exactly as it did before ``ligand`` existed."""
    spec = AnalysisSpec.default()
    assert spec.ligand is None
    assert spec.effective_ligand_selection == spec.ligand_selection
    assert spec.effective_binding_site_selection == spec.binding_site_selection
    assert spec.analysis_label is None


def test_effective_selections_follow_a_bound_ligand() -> None:
    spec = replace(AnalysisSpec.default(), ligand=LigandTarget(label="lig1", selection="resid 1"))
    assert spec.effective_ligand_selection == "resid 1"
    assert spec.effective_binding_site_selection == "(byres (protein and around 5 (resid 1))) and not name H*"
    assert spec.analysis_label == "lig1"


def test_an_explicit_binding_site_selection_wins() -> None:
    ligand = LigandTarget(label="lig1", selection="resid 1", binding_site_selection="protein and around 8 (resid 1)")
    spec = replace(AnalysisSpec.default(), ligand=ligand)
    assert spec.effective_binding_site_selection == "protein and around 8 (resid 1)"


def test_ligand_target_validates_its_label() -> None:
    """The label lands in filenames, so it obeys the same rule ``analysis_label`` does."""
    with pytest.raises(ValueError, match="alphanumerics and"):
        LigandTarget(label="lig 1", selection="resid 1")
    with pytest.raises(ValueError, match="non-empty selection"):
        LigandTarget(label="lig1", selection="")


@pytest.mark.parametrize("label", ["lig_1", "lig_2", "a_b"])
def test_ligand_target_rejects_underscored_labels(label: str) -> None:
    """An underscore would truncate on read-back and silently re-pool the ligands.

    ``LigandTarget(label="lig_1")`` used to be accepted, writing
    ``ligand-rmsd@lig_1.dat`` but publishing the metric ``ligand-rmsd@lig`` -- because the
    reader must stop at the first ``_``, that slot belonging to the sysname. Two ligands
    labelled ``lig_1`` and ``lig_2`` therefore passed the uniqueness check, produced the
    *same* metric, and were averaged together by ``build_stats_rows`` into one number
    reported as a single ligand's RMSD. That is the exact corruption this whole feature
    exists to prevent, so the label is rejected at construction.
    """
    with pytest.raises(ValueError, match="alphanumerics and"):
        LigandTarget(label=label, selection="resid 1")


def test_every_accepted_ligand_label_round_trips_to_its_metric() -> None:
    """End-to-end: the label written into the filename is the label read back out."""
    from amberstudio.worknodes.analysis.common import labeled_filename

    from amberscope.analysis.schema import analysis_label_for

    for label in ("lig1", "lig-2", "V0", "LIGA1"):
        target = LigandTarget(label=label, selection="resid 1")
        filename = labeled_filename("ligand-rmsd", ".dat", target.label)
        assert analysis_label_for(filename, "ligand-rmsd") == label


def test_a_per_ligand_child_of_a_shared_parent_is_rejected() -> None:
    """A mismarked chain head is caught at spec construction, not at injection.

    Such a child would be built once per ligand off a single shared parent node, so
    every ligand's child would describe the same parent's output.
    """

    def _shared_parent(spec, wnid, target): ...

    @per_ligand
    @derives_from(_shared_parent)
    def _ligand_child(spec, wnid, target): ...

    with pytest.raises(ValueError, match="marked `@per_ligand` but its parent is not"):
        AnalysisSpec(factories=(_shared_parent,), derived_factories=(_ligand_child,))


def test_ligand_scope_does_not_change_the_spec_arithmetic() -> None:
    """``@per_ligand`` is a marker, so ``__len__``, ``__or__`` and the env splitters
    are untouched -- the property that kept the other three markers cheap."""
    spec = AnalysisSpec.default()
    assert len(spec) == len(spec.factories) + len(spec.derived_factories) + len(spec.terminal_factories)
    merged = AnalysisSpec.ligand_rmsd() | AnalysisSpec.ligand_rmsd()
    assert len(merged.factories) == 1, "identity de-duplication still holds"
    kept, gated = spec.factories_for("binder")
    assert spec_module._ligand_rmsd in kept
    assert spec_module._protein_rmsd in [factory for factory, _missing in gated]
