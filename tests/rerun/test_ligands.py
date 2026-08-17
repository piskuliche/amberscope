"""The two ligand-scoping guards: pure policy, no I/O.

Everything here is a function call over an ``AnalysisSpec`` and a set of leg names,
which is the whole point of ``rerun/ligands.py`` existing as its own module: the
policy is decided once and asserted once, rather than twice over a staged tree.
"""

from __future__ import annotations

import pytest

from amberscope.injection.inject import dual_topology_ligands
from amberscope.injection.spec import AnalysisSpec, LigandTarget
from amberscope.rerun.ligands import (
    SINGLE_LIGAND_LEGS,
    LegPartition,
    check_edge_ligands,
    check_leg_ligand_scope,
    is_edge_sysname,
    partition_legs_for_ligands,
)

EDGE = "ejm31~jmc27"
VERTEX = "ejm31"

ONE_LIGAND = (LigandTarget(label="lig1", selection="resname L01"),)
TWO_LIGANDS = dual_topology_ligands()


# ---------------------------------------------------------------------------
# is_edge_sysname
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("sysname", "expected"),
    [(EDGE, True), (VERTEX, False), ("a~b~c", True), ("", False), ("lig-01", False)],
)
def test_an_edge_is_recognized_by_the_amberstudio_separator(sysname: str, expected: bool) -> None:
    assert is_edge_sysname(sysname) is expected


def test_the_separator_is_not_hardcoded() -> None:
    """The grammar belongs to amberstudio; a local copy of ``'~'`` would drift."""
    from amberstudio.systems import EDGE_SEPARATOR

    assert is_edge_sysname(f"src{EDGE_SEPARATOR}dst")


# ---------------------------------------------------------------------------
# Guard A -- CBFE's mixed legs
# ---------------------------------------------------------------------------


def test_the_single_ligand_legs_are_the_two_cbfe_binder_legs() -> None:
    """RBFE is uniform (both legs dual-topology); only CBFE splits the two ligands."""
    assert SINGLE_LIGAND_LEGS == frozenset({"binder_src", "binder_dst"})


@pytest.mark.parametrize("leg", sorted(SINGLE_LIGAND_LEGS))
def test_one_ligand_on_a_single_ligand_leg_is_exactly_right(leg: str) -> None:
    """The threshold is ``>= 2``, not "non-empty": a ``binder_src`` leg holds one
    ligand, and naming it is the only way to select it. There is no opt-out because
    there is nothing to opt out of."""
    check_leg_ligand_scope({leg}, ONE_LIGAND)


@pytest.mark.parametrize("leg", sorted(SINGLE_LIGAND_LEGS))
def test_two_ligands_on_a_single_ligand_leg_are_refused(leg: str) -> None:
    with pytest.raises(ValueError) as excinfo:
        check_leg_ligand_scope({"complex", leg}, TWO_LIGANDS)
    message = str(excinfo.value)
    assert leg in message
    # Both documented workarounds, including the S3 collision that makes the second
    # one incomplete without it -- the collector/reporter wnids carry no leg.
    assert "--leg complex" in message
    assert "--rerun-subprefix" in message


def test_two_ligands_on_dual_topology_legs_only_are_allowed() -> None:
    check_leg_ligand_scope({"complex", "binder"}, TWO_LIGANDS)


def test_no_ligands_is_never_a_leg_scope_problem() -> None:
    check_leg_ligand_scope({"binder_src", "binder_dst"}, ())


# ---------------------------------------------------------------------------
# Guard B -- an edge analysed with no ligand selections
# ---------------------------------------------------------------------------


def _check(sysname: str, legs: list[str], spec: AnalysisSpec, **kwargs: object) -> None:
    check_edge_ligands(sysname=sysname, legs=legs, spec=spec, ligands=(), **kwargs)  # type: ignore[arg-type]


def test_a_vertex_is_never_refused() -> None:
    """ABFE has one ligand and ``resname LIG`` already names it."""
    _check(VERTEX, ["complex"], AnalysisSpec.default())


def test_an_edge_with_per_ligand_factories_and_no_ligands_is_refused() -> None:
    with pytest.raises(ValueError) as excinfo:
        _check(EDGE, ["complex"], AnalysisSpec.default())
    message = str(excinfo.value)
    assert EDGE in message
    assert "resname LIG" in message
    # All three escape routes are named, or the user is stuck.
    assert "--dual-topology" in message
    assert "--ligand" in message
    assert "--allow-pooled-ligands" in message


def test_an_edge_with_ligands_passes() -> None:
    check_edge_ligands(sysname=EDGE, legs=["complex"], spec=AnalysisSpec.default(), ligands=TWO_LIGANDS)


@pytest.mark.parametrize(
    "spec",
    [AnalysisSpec.rem(), AnalysisSpec.protein_rmsd(), AnalysisSpec.report()],
    ids=["rem", "protein-rmsd", "report"],
)
def test_a_spec_with_no_ligand_scoped_factory_is_silent_on_an_edge(spec: AnalysisSpec) -> None:
    """Replica exchange, protein RMSD and the report describe the *system*. Nothing
    about them pools two ligands, so demanding a selection would be noise."""
    _check(EDGE, ["complex", "binder"], spec)


def test_contacts_on_the_binder_leg_alone_is_not_refused() -> None:
    """The gating refinement, and the reason guard B recomputes it rather than just
    asking whether the spec *contains* a per-ligand factory: ``_contacts`` is
    ``@requires("protein", "ligand")`` and the ligand-only binder environment drops
    it, so no node exists to pool anything."""
    _check(EDGE, ["binder"], AnalysisSpec.contacts())


def test_contacts_on_the_complex_leg_is_refused() -> None:
    with pytest.raises(ValueError):
        _check(EDGE, ["complex"], AnalysisSpec.contacts())


def test_one_surviving_leg_is_enough() -> None:
    """A run over both legs injects each separately; the complex leg still pools."""
    with pytest.raises(ValueError):
        _check(EDGE, ["binder", "complex"], AnalysisSpec.contacts())


def test_a_derived_factory_inherits_its_parents_ligand_scope() -> None:
    """``ContactFrequencySummary`` is not marked ``@per_ligand`` itself -- it inherits
    through ``derives_from(_contacts)``, and the guard must see that."""
    with pytest.raises(ValueError) as excinfo:
        _check(EDGE, ["complex"], AnalysisSpec.contacts())
    assert "contact_frequency" in str(excinfo.value)


def test_an_unknown_leg_disables_gating_rather_than_raising() -> None:
    """``env_for_leg`` raises ``KeyError`` for a leg outside the vocabulary. Erring
    towards the refusal is right: the guard is what stops a wasted download."""
    with pytest.raises(ValueError):
        _check(EDGE, ["not-a-leg"], AnalysisSpec.contacts())


# ---------------------------------------------------------------------------
# The escape hatch is scoped to guard B
# ---------------------------------------------------------------------------


def test_allow_pooled_ligands_suppresses_guard_b() -> None:
    _check(EDGE, ["complex"], AnalysisSpec.default(), allow_pooled_ligands=True)


def test_allow_pooled_ligands_does_not_touch_guard_a() -> None:
    """Guard A takes no such flag: two ligands on a one-ligand leg has no correct
    reading, so there is nothing to allow."""
    with pytest.raises(ValueError):
        check_leg_ligand_scope({"binder_src"}, TWO_LIGANDS)


# ---------------------------------------------------------------------------
# partition_legs_for_ligands -- guard A's fork
# ---------------------------------------------------------------------------


def test_the_cbfe_selection_splits_three_ways() -> None:
    """The shape guard A exists for: a dual-topology leg plus both single-ligand
    legs, two ligands requested. ``complex`` keeps both; each binder leg keeps
    exactly the ligand it physically holds, matched positionally against
    ``dual_topology_ligands()``'s own ``(lig1, lig2)`` order."""
    partitions = partition_legs_for_ligands({"complex", "binder_src", "binder_dst"}, TWO_LIGANDS)
    assert partitions == (
        LegPartition(legs=("complex",), ligands=TWO_LIGANDS, suffix=""),
        LegPartition(legs=("binder_src",), ligands=(TWO_LIGANDS[0],), suffix="_binder_src"),
        LegPartition(legs=("binder_dst",), ligands=(TWO_LIGANDS[1],), suffix="_binder_dst"),
    )


@pytest.mark.parametrize(
    "legs",
    [
        {"complex"},
        {"binder"},
        {"complex", "binder"},
    ],
    ids=["complex-only", "binder-only", "rbfe-both-dual-topology-legs"],
)
def test_a_selection_with_no_single_ligand_leg_never_splits(legs: set[str]) -> None:
    """RBFE's two legs (``complex``, ``binder``) are both dual-topology -- neither is
    in ``SINGLE_LIGAND_LEGS`` -- so this is the ABFE/RBFE case: exactly one
    partition, unchanged, bit-identical to the pre-partitioning behaviour."""
    sorted_legs = tuple(sorted(legs))
    assert partition_legs_for_ligands(legs, TWO_LIGANDS) == (
        LegPartition(legs=sorted_legs, ligands=TWO_LIGANDS, suffix=""),
    )


@pytest.mark.parametrize("ligands", [(), ONE_LIGAND], ids=["no-ligands", "one-ligand"])
def test_fewer_than_two_ligands_never_splits_even_with_a_single_ligand_leg(
    ligands: tuple[LigandTarget, ...],
) -> None:
    """The threshold is guard A's own: ``len(ligands) >= 2``. Below that there is
    nothing to disambiguate, so the selection passes through unchanged even though
    ``binder_src`` is present."""
    legs = {"complex", "binder_src"}
    assert partition_legs_for_ligands(legs, ligands) == (
        LegPartition(legs=tuple(sorted(legs)), ligands=tuple(ligands), suffix=""),
    )


def test_two_single_ligand_legs_with_no_dual_topology_leg_still_splits() -> None:
    """The motivating case for using guard A's own condition rather than "a
    dual-topology leg is also present": ``--leg binder_src --leg binder_dst
    --dual-topology`` selects no dual-topology leg at all, and is refused by guard A
    today -- so it must be partitioned too, into two single-ligand partitions and no
    base (``complex``/``binder``) partition."""
    partitions = partition_legs_for_ligands({"binder_src", "binder_dst"}, TWO_LIGANDS)
    assert partitions == (
        LegPartition(legs=("binder_src",), ligands=(TWO_LIGANDS[0],), suffix="_binder_src"),
        LegPartition(legs=("binder_dst",), ligands=(TWO_LIGANDS[1],), suffix="_binder_dst"),
    )


def test_every_partition_of_a_split_selection_satisfies_guard_a() -> None:
    """The fork answers the refusal rather than merely avoiding it: each of the
    partitions it returns must itself pass the very guard that split them out."""
    partitions = partition_legs_for_ligands({"complex", "binder_src", "binder_dst"}, TWO_LIGANDS)
    for partition in partitions:
        check_leg_ligand_scope(partition.legs, partition.ligands)


def test_ligand_leg_assignment_is_positional_not_by_label() -> None:
    """Matched by *position* in the ligand list, per ``_LIGAND_INDEX_BY_LEG``'s own
    docstring -- not by ``LigandTarget.label`` text, which would break the moment a
    caller names their own labels via ``--ligand``."""
    custom = (
        LigandTarget(label="zzz", selection="resname AAA"),
        LigandTarget(label="aaa", selection="resname ZZZ"),
    )
    partitions = partition_legs_for_ligands({"binder_src", "binder_dst"}, custom)
    by_legs = {partition.legs: partition for partition in partitions}
    assert by_legs[("binder_src",)].ligands == (custom[0],)
    assert by_legs[("binder_dst",)].ligands == (custom[1],)


def test_more_than_two_ligands_are_passed_through_whole_to_the_dual_topology_partition() -> None:
    """Only positions 0 and 1 are meaningful to a single-ligand leg; the
    dual-topology partition gets the full list regardless of its length."""
    three = TWO_LIGANDS + (LigandTarget(label="lig3", selection="resname L03"),)
    partitions = partition_legs_for_ligands({"complex", "binder_src", "binder_dst"}, three)
    by_legs = {partition.legs: partition for partition in partitions}
    assert by_legs[("complex",)].ligands == three
    assert by_legs[("binder_src",)].ligands == (three[0],)
    assert by_legs[("binder_dst",)].ligands == (three[1],)


def test_the_legs_are_deduplicated_and_sorted() -> None:
    partitions = partition_legs_for_ligands(["complex", "complex", "binder_src"], ONE_LIGAND)
    assert partitions == (LegPartition(legs=("binder_src", "complex"), ligands=ONE_LIGAND, suffix=""),)


def test_the_partition_order_is_dual_topology_then_src_then_dst() -> None:
    """Order matters for readers of ``units()``/dry-run output, and is documented as
    dual-topology-first, ``binder_src``, then ``binder_dst`` -- independent of the
    order legs were passed in."""
    partitions = partition_legs_for_ligands({"binder_dst", "binder_src", "complex"}, TWO_LIGANDS)
    assert [p.suffix for p in partitions] == ["", "_binder_src", "_binder_dst"]
