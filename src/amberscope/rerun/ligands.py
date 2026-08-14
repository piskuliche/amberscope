"""Ligand-scoping policy for a re-analysis run: the two pre-flight guards.

A backup carries **no** ``RunConfigFile``, so ``timask``/``scmask`` -- the only
in-band record of which atoms are the transforming ligands -- are unrecoverable.
Every ligand selection therefore has to come from the user, and the two ways of
getting it wrong both fail *late* and *quietly*:

* **An edge re-analysed with no ligands at all.**  Every ``@per_ligand`` factory
  runs exactly once against ``AnalysisSpec.ligand_selection``, whose default is
  ``"resname LIG"`` -- the ABFE resname.  On an RBFE edge (``L01``/``L02``) that
  dies with ``Ligand selection matched 0 atoms`` *after* the whole backup has been
  downloaded, sliced and staged.  Guard B (:func:`check_edge_ligands`).
* **Two ligands applied to a leg that only holds one.**  CBFE is mixed: its
  ``complex`` leg is dual-topology, but ``binder_src`` and ``binder_dst`` each hold
  a *single* ligand.  Pointing a second ``LigandTarget`` at such a leg does not
  fail -- ``resname L02`` there most likely matches a water molecule, and the run
  publishes a plausible-looking series for it.  Guard A
  (:func:`check_leg_ligand_scope`).

Both live here rather than in the flow or the runner so the two callers share one
implementation, and so the whole policy is testable with no I/O.

Guard A is also a **fork**, not only a wall.  :func:`partition_legs_for_ligands`
answers the question the refusal poses -- "what would a ligand-coherent selection
have been?" -- so :class:`~amberscope.rerun.runner.S3BackupAnalysisRunner` can split
one invocation into several ligand-coherent runs instead of exiting.  The refusal
stays reachable (``--no-auto-legs``) and stays the *only* correct answer for a caller
that cannot split: :class:`~amberscope.flows.rerun.ScopeRerunFlow` builds exactly one
graph, so it still calls :func:`check_leg_ligand_scope` directly.

Import direction
----------------
``injection/*`` must never import from ``rerun/``.  This module depends on
``injection.spec`` (for the env gating and the ``@per_ligand`` marker) and on
``rerun.keys`` (for the leg vocabulary), and nothing depends on it in the other
direction.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, Sequence

from amberstudio.systems import EDGE_SEPARATOR

from amberscope.injection.spec import AnalysisSpec, LigandTarget, is_per_ligand
from amberscope.rerun.keys import env_for_leg

__all__ = (
    "SINGLE_LIGAND_LEGS",
    "LegPartition",
    "is_edge_sysname",
    "check_leg_ligand_scope",
    "check_edge_ligands",
    "partition_legs_for_ligands",
)

#: Legs that hold exactly **one** ligand even on a dual-topology edge.
#:
#: CBFE splits the alchemical transformation across legs: the complex leg carries
#: both ligands (``_CBFE_MASKS`` uses ``:1``/``:2``), while ``binder_src`` and
#: ``binder_dst`` each hold their own single ligand in water.  RBFE is uniform --
#: both of its legs are dual-topology -- so it never appears here.
SINGLE_LIGAND_LEGS = frozenset({"binder_src", "binder_dst"})

#: Which ligand of a dual-topology pair each single-ligand leg holds, **by position**
#: in the ligand list.
#:
#: Positional rather than by label, because the pair comes from
#: :func:`~amberscope.injection.inject.dual_topology_ligands`, whose own labels are
#: documented as positional: ``lig1`` is the *source* ligand (``resname L01``) and
#: ``lig2`` the *destination* one (``resname L02``) -- exactly what ``binder_src``
#: and ``binder_dst`` respectively hold.  Matching on the label text would break the
#: moment a caller passes ``--ligand`` with names of its own.
#:
#: The insertion order (src, then dst) is also the order
#: :func:`partition_legs_for_ligands` emits its single-ligand partitions in.
_LIGAND_INDEX_BY_LEG: dict[str, int] = {"binder_src": 0, "binder_dst": 1}


def is_edge_sysname(sysname: str) -> bool:
    """Whether ``sysname`` names an edge (a transformation) rather than a vertex.

    Delegates to amberstudio's :data:`~amberstudio.systems.EDGE_SEPARATOR` rather
    than hardcoding ``"~"``, so the two cannot drift.

    Parameters
    ----------
    sysname : str
        The system name as it appears in the backup's run-group directory.

    Returns
    -------
    bool

    Examples
    --------
    >>> is_edge_sysname("ejm31~jmc27")
    True
    >>> is_edge_sysname("ejm31")
    False
    """
    return EDGE_SEPARATOR in sysname


def check_leg_ligand_scope(legs: Iterable[str], ligands: Sequence[LigandTarget]) -> None:
    """Refuse two or more ligands on a leg that physically holds one (guard A).

    ``inject_analysis`` takes a **flat** ``Sequence[LigandTarget]`` and applies it to
    every selected target: ``TargetNode`` has no ``leg`` field and ``_ENV_BY_LEG``
    collapses ``binder_src``/``binder_dst`` into ``binder``, so the injector
    structurally cannot vary the ligand list per leg.  ``ScopeRerunSource.leg`` does
    keep the distinction, so the rerun layer can enforce the rule the injector
    cannot express.

    Note the ``>= 2`` threshold: a *single* ``LigandTarget`` on a ``binder_src`` leg
    is exactly the right thing to ask for -- that leg has one ligand and it needs a
    selection -- so there is deliberately no opt-out for this guard.

    A caller that *can* split the run calls :func:`partition_legs_for_ligands`
    instead, which answers this refusal rather than raising it.  This message stays
    reachable behind ``scopererun --no-auto-legs``, and stays the only correct
    outcome for :class:`~amberscope.flows.rerun.ScopeRerunFlow`, which builds one
    graph and has nothing to split it into.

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
        "replaces. The ligand list is flat and applies to every leg, because TargetNode carries "
        "no leg and the injector collapses binder_src/binder_dst into one 'binder' environment.\n"
        "Either:\n"
        "  * restrict this invocation to the dual-topology leg, e.g. --leg complex; or\n"
        "  * run the single-ligand legs separately with one --ligand, AND a distinct "
        "--rerun-subprefix -- the collector/reporter node ids ('scope_trial_collect', "
        "'scope_trial_report') carry no leg component, so two runs over one group would "
        "otherwise overwrite each other in S3."
    )


@dataclass(frozen=True)
class LegPartition:
    """One ligand-coherent slice of a leg selection.

    The unit a campaign sweep iterates over together with a run group: a set of
    legs, the ligands that are physically present on *all* of them, and the suffix
    that keeps this slice's outputs from colliding with its siblings'.

    Attributes
    ----------
    legs : tuple[str, ...]
        The legs this partition analyses, sorted.  Disjoint from every sibling
        partition's, so no payload byte is ever downloaded twice.
    ligands : tuple[LigandTarget, ...]
        The ligand list to forward to ``inject_analysis`` **for these legs only**.
        The injector takes one flat list per call, which is precisely why the legs
        have to be split before it is reached rather than after.
    suffix : str
        ``""`` for the dual-topology partition, ``"_binder_src"`` /
        ``"_binder_dst"`` for the single-ligand ones.  It is appended to the S3
        sub-prefix and to the staging directory, because ``scope_trial_collect``
        and ``scope_trial_report`` are fixed node ids carrying no leg component --
        two partitions publishing under one prefix would overwrite each other, and
        two partitions staging into one ``cwd`` would collide on disk first.

        The empty string is deliberate: a run that does *not* split keeps exactly
        the keys and paths it has today.

    Examples
    --------
    >>> LegPartition(legs=("complex",), ligands=(), suffix="").suffix
    ''
    """

    legs: tuple[str, ...]
    ligands: tuple[LigandTarget, ...]
    suffix: str = ""


def partition_legs_for_ligands(
    legs: Iterable[str],
    ligands: Sequence[LigandTarget],
) -> tuple[LegPartition, ...]:
    """Split a leg selection into ligand-coherent partitions (guard A's fork).

    The rule is guard A's condition, answered instead of refused: when two or more
    ligands were requested **and** the selection includes a member of
    :data:`SINGLE_LIGAND_LEGS`, the legs are split so that every partition carries
    only ligands its legs actually hold.  The dual-topology legs keep the whole
    list; ``binder_src`` keeps ligand 1 and ``binder_dst`` keeps ligand 2, matched
    **positionally** (see :data:`_LIGAND_INDEX_BY_LEG`).

    In every other case exactly one partition comes back, carrying the selection
    unchanged.  That is the load-bearing half of this function: ABFE and RBFE never
    reach the split branch (RBFE's two legs are both dual-topology), so their graphs,
    their staging paths and their published S3 keys are bit-identical to what they
    were before this function existed.

    Note the condition is guard A's, *not* "a dual-topology leg is also present":
    ``--leg binder_src --leg binder_dst --dual-topology`` selects no dual-topology
    leg at all and is refused today, so it must be partitioned too -- otherwise the
    fork would leave the one invocation shape guard A exists for unhandled.  The
    result of that is two single-ligand partitions and no base one.

    Parameters
    ----------
    legs : Iterable[str]
        The legs this run will analyse, e.g. ``{"complex", "binder_src"}``.
    ligands : Sequence[LigandTarget]
        The flat ligand list the caller asked for.  A list longer than two is
        passed through whole to the dual-topology partition; only positions 0 and 1
        are meaningful to a single-ligand leg.

    Returns
    -------
    tuple[LegPartition, ...]
        At least one, ordered dual-topology first, then ``binder_src``, then
        ``binder_dst``.  Every partition satisfies :func:`check_leg_ligand_scope`.

    Examples
    --------
    >>> from amberscope.injection.inject import dual_topology_ligands
    >>> mixed = partition_legs_for_ligands(("complex", "binder_src", "binder_dst"), dual_topology_ligands())
    >>> [(part.legs, part.suffix) for part in mixed]
    [(('complex',), ''), (('binder_src',), '_binder_src'), (('binder_dst',), '_binder_dst')]
    >>> [[ligand.label for ligand in part.ligands] for part in mixed]
    [['lig1', 'lig2'], ['lig1'], ['lig2']]

    An RBFE edge holds both ligands on both legs, so nothing is split:

    >>> rbfe = partition_legs_for_ligands(("complex", "binder"), dual_topology_ligands())
    >>> [(part.legs, part.suffix) for part in rbfe]
    [(('binder', 'complex'), '')]
    """
    selected = tuple(sorted(set(legs)))
    requested = tuple(ligands)
    single = [leg for leg in selected if leg in SINGLE_LIGAND_LEGS]

    if len(requested) < 2 or not single:
        return (LegPartition(legs=selected, ligands=requested, suffix=""),)

    partitions: list[LegPartition] = []
    dual_topology = tuple(leg for leg in selected if leg not in SINGLE_LIGAND_LEGS)
    if dual_topology:
        partitions.append(LegPartition(legs=dual_topology, ligands=requested, suffix=""))
    for leg, index in _LIGAND_INDEX_BY_LEG.items():
        if leg in single:
            partitions.append(LegPartition(legs=(leg,), ligands=(requested[index],), suffix=f"_{leg}"))
    return tuple(partitions)


def check_edge_ligands(
    *,
    sysname: str,
    legs: Iterable[str],
    spec: AnalysisSpec,
    ligands: Sequence[LigandTarget],
    allow_pooled_ligands: bool = False,
) -> None:
    """Refuse an edge re-analysed with no ligand selections at all (guard B).

    Fires only when a ligand-scoped factory would actually be *built*: gating is
    computed exactly as :func:`~amberscope.injection.inject.inject_analysis`
    computes it -- ``spec.factories_for(env)``, ``derived_factories_for(env)`` and
    ``terminal_factories_for(env)`` against ``env_for_leg(leg)`` -- so
    ``--leg binder --analysis contacts`` is **not** refused: ``_contacts`` is
    ``@requires("protein", "ligand")`` and the ligand-only binder environment gates
    it out, leaving nothing that could pool.  A replica-exchange-only, protein-RMSD-only
    or report-only spec is silent for the same reason.

    Parameters
    ----------
    sysname : str
        The backup run group's system name.  A vertex sysname is never refused:
        it has one ligand, and ``"resname LIG"`` is already correct for it.
    legs : Iterable[str]
        The legs this run will analyse.  A leg outside the known vocabulary
        disables gating for itself, matching ``missing_capabilities``' treatment of
        an unknown environment.
    spec : AnalysisSpec
        The spec about to be injected.
    ligands : Sequence[LigandTarget]
        The ligand list.  A non-empty one always passes -- the user has said what
        they mean.
    allow_pooled_ligands : bool, default False
        Escape hatch, skipping **this guard only**.  Guard A still applies.

    Raises
    ------
    ValueError
        When ``sysname`` is an edge, ``ligands`` is empty, and at least one
        ligand-scoped factory survives gating on at least one selected leg.

    Examples
    --------
    >>> check_edge_ligands(
    ...     sysname="ejm31", legs=["complex"], spec=AnalysisSpec.default(), ligands=()
    ... )
    >>> check_edge_ligands(
    ...     sysname="ejm31~jmc27", legs=["complex"], spec=AnalysisSpec.rem(), ligands=()
    ... )
    """
    if ligands or allow_pooled_ligands or not is_edge_sysname(sysname):
        return

    pooled = _pooled_factories(spec, legs)
    if not pooled:
        return

    raise ValueError(
        f"'{sysname}' is a dual-topology edge (it carries the '{EDGE_SEPARATOR}' separator) and "
        f"{len(pooled)} ligand-scoped analysis/analyses would run without a ligand selection: "
        f"{', '.join(pooled)}. Each would fall back to the shared ligand selection "
        f"({spec.ligand_selection!r}) and produce one unlabeled series where there are two "
        "ligands -- and an edge built by amberstudio names them 'L01'/'L02', so the shipped "
        "ABFE default matches no atoms at all and every one of those nodes dies at run time "
        "with 'Ligand selection matched 0 atoms', after the whole backup has been downloaded.\n"
        "A backup carries no RunConfigFile, so timask/scmask cannot be recovered -- the "
        "selections have to come from you:\n"
        "  * --dual-topology            (resname L01 / resname L02, labeled lig1 / lig2); or\n"
        '  * --ligand "lig1=resname L01" --ligand "lig2=resname L02"; or\n'
        "  * --allow-pooled-ligands     to run anyway with one pooled, unlabeled series."
    )


def _pooled_factories(spec: AnalysisSpec, legs: Iterable[str]) -> list[str]:
    """Return the names of ligand-scoped factories surviving gating on any leg.

    Gating is resolved per leg and unioned, because a run over several legs injects
    each one separately: one leg keeping a ligand-scoped factory is enough to pool.
    """
    pooled: dict[str, None] = {}
    for leg in sorted(set(legs)):
        try:
            env: str | None = env_for_leg(leg)
        except KeyError:
            # Unknown leg -> no gating, exactly as `missing_capabilities` treats an
            # environment absent from `ENV_CAPABILITIES`. Erring towards raising is
            # right here: the guard is what stops a wasted download.
            env = None
        kept = (*spec.factories_for(env)[0], *spec.derived_factories_for(env)[0], *spec.terminal_factories_for(env)[0])
        for factory in kept:
            if is_per_ligand(factory):
                pooled[str(getattr(factory, "__name__", "factory")).lstrip("_")] = None
    return list(pooled)
