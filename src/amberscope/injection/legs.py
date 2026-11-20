"""Leg vocabulary: which ligands a CBFE leg physically holds, and what env it is.

Why this lives under ``injection/``
-----------------------------------

Every symbol here started in ``rerun/`` -- :data:`SINGLE_LIGAND_LEGS` and
:func:`check_leg_ligand_scope` in ``rerun/ligands.py``, :func:`env_for_leg` in
``rerun/keys.py`` -- because for a long time the *only* consumer that knew a leg
from an environment was the backup reader.  ``rerun/ligands.py`` states the import
rule that follows from that layering: **``injection/*`` must never import from
``rerun/``.**

Supporting per-leg ligand scoping on a **live** flow puts a second consumer on the
other side of that line, so the vocabulary moves here and ``rerun/`` re-exports it.
That is a move, not a fork: ``rerun.keys.env_for_leg`` and
``rerun.ligands.check_leg_ligand_scope`` keep their names, their behaviour and their
place in each module's ``__all__``, and there is still exactly one definition of
each.

The leg is not the environment
------------------------------

Three legs, two environments.  ``binder_src`` and ``binder_dst`` are both a ligand
in water, so they gate identically (:func:`env_for_leg` collapses them to
``"binder"``) -- but they hold **different** ligands, so they must not be *analysed*
identically.  Keeping both mappings in one module is what makes that distinction
hard to lose: :func:`env_for_leg` answers "what can I compute here", and
:func:`ligands_for_leg` answers "on what".
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Iterable, Optional, Sequence

if TYPE_CHECKING:  # pragma: no cover - annotations only
    # Import-time would be a cycle: `spec` imports `selectors`, and `selectors`
    # imports this module for the leg vocabulary. Nothing here touches a
    # `LigandTarget` at runtime beyond passing it along, so the annotation is enough.
    from amberscope.injection.spec import LigandTarget

__all__ = (
    "ENV_BY_LEG",
    "KNOWN_LEGS",
    "SINGLE_LIGAND_LEGS",
    "check_leg_ligand_scope",
    "env_for_leg",
    "ligands_for_leg",
)

#: Every leg name that can appear in a production trial work node id, **longest
#: first**.
#:
#: The order is load-bearing where this feeds a regex alternation
#: (``selectors.TRIAL_WNID_RE``): Python's ``|`` is first-match, not longest-match,
#: so a ``binder`` alternative placed before ``binder_src`` would match the prefix
#: of ``t1_binder_src_cbfeproduction`` and silently hand back the wrong leg -- and a
#: corrupted flow name (``"src_cbfeproduction"``) with it.
#:
#: ``vacuum`` is the gas-phase production leg of ``FlowASFEProduction`` /
#: ``FlowRSFEProduction`` (``t{trial}_vacuum_{name}``, built by ``vacuum_leg="md"`` or
#: ``"both"``).
KNOWN_LEGS: tuple[str, ...] = ("binder_src", "binder_dst", "complex", "vacuum", "binder", "target")

#: Legs that hold exactly **one** ligand even on a dual-topology edge.
#:
#: CBFE splits the alchemical transformation across legs: the complex leg carries
#: both ligands (``_CBFE_MASKS`` uses ``:1``/``:2``), while ``binder_src`` and
#: ``binder_dst`` each hold their own single ligand in water.  RBFE is uniform --
#: both of its legs are dual-topology -- so it never appears here.
SINGLE_LIGAND_LEGS = frozenset({"binder_src", "binder_dst"})

#: Leg -> injection environment.  Six legs, four environments.
ENV_BY_LEG: dict[str, str] = {
    "complex": "complex",
    "binder": "binder",
    "binder_src": "binder",
    "binder_dst": "binder",
    "target": "target",
    "vacuum": "vacuum",
}

#: Which ligand of a dual-topology pair each single-ligand leg holds, **by position**
#: in the ligand list.
#:
#: Positional rather than by label, because the pair comes from
#: :func:`~amberscope.injection.inject.dual_topology_ligands`, whose own labels are
#: documented as positional: ``lig1`` is the *source* ligand (``resname L01``) and
#: ``lig2`` the *destination* one (``resname L02``) -- exactly what ``binder_src``
#: and ``binder_dst`` respectively hold.  Matching on the label text would break the
#: moment a caller passes ``--ligand`` with names of its own.
_LIGAND_INDEX_BY_LEG: dict[str, int] = {"binder_src": 0, "binder_dst": 1}


def env_for_leg(leg: str) -> str:
    """Map a leg name onto an injection environment.

    Parameters
    ----------
    leg : str
        One of :data:`KNOWN_LEGS`.

    Returns
    -------
    str
        ``"complex"``, ``"binder"``, ``"target"`` or ``"vacuum"``.  ``binder_src`` and
        ``binder_dst`` collapse to ``binder``: capability gating cannot tell them
        apart, and should not -- both are a ligand in water.

    Raises
    ------
    KeyError
        If ``leg`` is not a known leg.

    Examples
    --------
    >>> env_for_leg("binder_dst")
    'binder'
    >>> env_for_leg("complex")
    'complex'
    """
    return ENV_BY_LEG[leg]


def ligands_for_leg(leg: Optional[str], ligands: Sequence[LigandTarget]) -> tuple[LigandTarget, ...]:
    """Return the ligands ``leg`` physically holds, out of a dual-topology pair.

    The per-leg counterpart of :func:`env_for_leg`, and the whole reason a live CBFE
    flow can be analysed in one ``inject_analysis`` call: the injector applies one
    flat ligand list to every target unless a target carries its own, and this is
    what a target's own list is computed with.

    Parameters
    ----------
    leg : str or None
        A member of :data:`KNOWN_LEGS`.  ``None`` (an unrecognised node id) is
        treated as dual-topology, i.e. everything is returned -- the same thing that
        happens today, so an unparsed target keeps its current behaviour.
    ligands : Sequence[LigandTarget]
        The caller's full list.  Fewer than two entries is returned unchanged: there
        is nothing to scope, and a single ligand on a ``binder_src`` leg is exactly
        the right request.

    Returns
    -------
    tuple[LigandTarget, ...]

    Examples
    --------
    >>> from amberscope.injection.inject import dual_topology_ligands
    >>> pair = dual_topology_ligands()
    >>> [lig.label for lig in ligands_for_leg("complex", pair)]
    ['lig1', 'lig2']
    >>> [lig.label for lig in ligands_for_leg("binder_src", pair)]
    ['lig1']
    >>> [lig.label for lig in ligands_for_leg("binder_dst", pair)]
    ['lig2']
    """
    requested = tuple(ligands)
    if len(requested) < 2 or leg not in SINGLE_LIGAND_LEGS:
        return requested
    return (requested[_LIGAND_INDEX_BY_LEG[leg]],)


def check_leg_ligand_scope(legs: Iterable[str], ligands: Sequence[LigandTarget]) -> None:
    """Refuse two or more ligands on a leg that physically holds one (guard A).

    Note the ``>= 2`` threshold: a *single* ``LigandTarget`` on a ``binder_src`` leg
    is exactly the right thing to ask for -- that leg has one ligand and it needs a
    selection -- so there is deliberately no opt-out for this guard.

    Two callers answer this refusal instead of raising it, each in the way its layer
    can afford.  ``S3BackupAnalysisRunner`` splits the run into ligand-coherent
    partitions (:func:`~amberscope.rerun.ligands.partition_legs_for_ligands`), one
    pipeline each.  :func:`~amberscope.injection.inject.inject_cbfe_analysis` scopes
    the ligands *per target* with :func:`ligands_for_leg` inside a single graph,
    which is the only option open to a live flow -- a flow has one leaf, so it cannot
    be split.  The refusal stays reachable for callers that do neither:
    ``scopererun --no-auto-legs`` and
    :class:`~amberscope.flows.rerun.ScopeRerunFlow`, which builds one graph from a
    caller-supplied flat list and has nothing to split it into.

    Parameters
    ----------
    legs : Iterable[str]
        The legs this run will analyse, e.g. ``{"complex", "binder_src"}``.
    ligands : Sequence[LigandTarget]
        The flat ligand list about to be forwarded to ``inject_analysis``.

    Raises
    ------
    ValueError
        When ``len(ligands) >= 2`` and at least one selected leg is in
        :data:`SINGLE_LIGAND_LEGS`.

    Examples
    --------
    >>> from amberscope.injection.spec import LigandTarget
    >>> check_leg_ligand_scope({"complex"}, [LigandTarget("lig1", "resname L01")])
    >>> check_leg_ligand_scope({"binder_src"}, [LigandTarget("lig1", "resname L01")])
    """
    if len(ligands) < 2:
        return
    offending = sorted(set(legs) & SINGLE_LIGAND_LEGS)
    if not offending:
        return
    labels = ", ".join(ligand.label for ligand in ligands)
    raise ValueError(
        f"{len(ligands)} ligands ({labels}) were requested, but the selection includes "
        f"single-ligand leg(s): {', '.join(offending)}. A CBFE binder_src/binder_dst leg holds "
        "exactly one ligand, so the second selection would most likely match a water molecule "
        "and publish a plausible-looking series for it -- strictly worse than the failure it "
        "replaces.\n"
        "Either:\n"
        "  * restrict this invocation to the dual-topology leg, e.g. --leg complex; or\n"
        "  * run the single-ligand legs separately with one --ligand, AND a distinct "
        "--rerun-subprefix -- the collector/reporter node ids ('scope_trial_collect', "
        "'scope_trial_report') carry no leg component, so two runs over one group would "
        "otherwise overwrite each other in S3; or\n"
        "  * on a LIVE flow, use `inject_cbfe_analysis`, which scopes the ligands per leg "
        "inside one graph and needs no split at all."
    )
