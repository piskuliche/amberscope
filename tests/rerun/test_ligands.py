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
    check_edge_ligands,
    check_leg_ligand_scope,
    is_edge_sysname,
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
