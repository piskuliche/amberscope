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

Import direction
----------------
``injection/*`` must never import from ``rerun/``.  This module depends on
``injection.spec`` (for the env gating and the ``@per_ligand`` marker) and on
``rerun.keys`` (for the leg vocabulary), and nothing depends on it in the other
direction.
"""

from __future__ import annotations

from typing import Iterable, Sequence

from amberstudio.systems import EDGE_SEPARATOR

from amberscope.injection.spec import AnalysisSpec, LigandTarget, is_per_ligand
from amberscope.rerun.keys import env_for_leg

__all__ = ("SINGLE_LIGAND_LEGS", "is_edge_sysname", "check_leg_ligand_scope", "check_edge_ligands")

#: Legs that hold exactly **one** ligand even on a dual-topology edge.
#:
#: CBFE splits the alchemical transformation across legs: the complex leg carries
#: both ligands (``_CBFE_MASKS`` uses ``:1``/``:2``), while ``binder_src`` and
#: ``binder_dst`` each hold their own single ligand in water.  RBFE is uniform --
#: both of its legs are dual-topology -- so it never appears here.
SINGLE_LIGAND_LEGS = frozenset({"binder_src", "binder_dst"})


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
