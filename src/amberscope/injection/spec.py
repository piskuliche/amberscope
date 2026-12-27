"""Declarative description of the analysis subgraph to attach per target.

An :class:`AnalysisSpec` bundles two things:

* **factories** -- callables that build one analysis work node for a given
  ``(wnid, target)`` pair.  ``factories`` produce nodes hanging directly off the
  target (or off its :class:`~amberscope.worknodes.stateslice.ScopeStateSlice`);
  ``derived_factories`` produce second-level nodes wired after *one* named
  ``factories`` entry, for analyses that read another node's output rather than
  the trajectory; ``terminal_factories`` produce fan-in nodes wired *after* all
  of them, which is exactly the shape ``TrajectoryAnalysisFlow`` uses for
  ``AnalysisHTMLReport``.
* **shared parameters** -- selection strings and block-averaging knobs, lifted
  from ``ideayacustom.customflows.trajectoryanalysis.TrajectoryAnalysisFlow`` so
  the defaults match what that flow already ships.

Specs compose with ``|``; the left-hand side's parameters win on conflict.

Note
----
The plan describes factories as ``Callable[[str, TargetNode], BaseWorkNode]``.
They are stored here as ``Callable[[AnalysisSpec, str, TargetNode], BaseWorkNode]``
so a factory can read the shared parameters of whichever spec it ends up in
after a ``|`` merge.  :meth:`AnalysisSpec.bound_factories` returns the
two-argument form for callers that want the documented signature.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from functools import partial
from typing import Any, Callable, Literal, Optional, Union

from amberstudio.primitives import ResourceRequest
from amberstudio.worknodes import BaseWorkNode
from amberstudio.worknodes.analysis.common import validate_analysis_label
from amberstudio.worknodes.analysis.hbonds import ProteinLigandHBondAnalysis
from amberstudio.worknodes.analysis.rmsd import (
    BindingSiteRMSD,
    BindingSiteRMSF,
    LigandRMSD,
    ProteinRMSD,
)

from amberscope.injection.selectors import ENV_CAPABILITIES, TargetNode

__all__ = (
    "AnalysisSpec",
    "LigandTarget",
    "SpecFactory",
    "BoundFactory",
    "requires",
    "factory_requirements",
    "missing_capabilities",
    "derives_from",
    "derived_parent",
    "attaches_to_target",
    "is_target_attached",
    "per_ligand",
    "is_per_ligand",
)

#: Factory as stored on a spec.
SpecFactory = Callable[["AnalysisSpec", str, TargetNode], BaseWorkNode]
#: Factory with its spec already bound -- the shape described in the plan.
BoundFactory = Callable[[str, TargetNode], BaseWorkNode]


def requires(*capabilities: str) -> Callable[[SpecFactory], SpecFactory]:
    """Mark a factory as needing the given environment capabilities.

    The marker is set as a ``requires`` attribute **on the factory itself**; no
    wrapper function is created.  That matters twice over: :meth:`AnalysisSpec.__or__`
    de-duplicates factories by identity, and module-level factories pickle by
    reference, so a wrapper would break both spec composition and pipeline
    checkpointing.

    Parameters
    ----------
    *capabilities : str
        Capability names, matched against
        :data:`~amberscope.injection.selectors.ENV_CAPABILITIES` -- currently
        ``"protein"``, ``"ligand"`` and ``"water"``.

    Returns
    -------
    Callable[[SpecFactory], SpecFactory]
        Decorator returning the *same* factory object, now marked.

    Examples
    --------
    >>> @requires("protein", "ligand")
    ... def _example(spec, wnid, target): ...
    >>> sorted(factory_requirements(_example))
    ['ligand', 'protein']
    """
    marker = frozenset(capabilities)

    def decorate(factory: SpecFactory) -> SpecFactory:
        factory.requires = marker  # type: ignore[attr-defined]
        return factory

    return decorate


def factory_requirements(factory: Callable[..., object]) -> frozenset[str]:
    """Return the capabilities ``factory`` needs, empty when it is unmarked.

    Parameters
    ----------
    factory : Callable
        A spec factory, marked with :func:`requires` or not.

    Returns
    -------
    frozenset[str]
        An unmarked factory reports ``frozenset()`` and is therefore compatible
        with every environment.
    """
    return frozenset(getattr(factory, "requires", ()))


def missing_capabilities(factory: Callable[..., object], env: Optional[str]) -> frozenset[str]:
    """Return what ``env`` lacks for ``factory``, empty when it is compatible.

    Parameters
    ----------
    factory : Callable
        A spec factory.
    env : str or None
        Environment label, typically ``TargetNode.env``.  ``None`` -- or any
        environment absent from
        :data:`~amberscope.injection.selectors.ENV_CAPABILITIES` -- disables
        gating entirely and always reports ``frozenset()``.

    Returns
    -------
    frozenset[str]
        Capabilities the factory needs that the environment does not provide.
    """
    if env is None or env not in ENV_CAPABILITIES:
        return frozenset()
    return factory_requirements(factory) - ENV_CAPABILITIES[env]


def derives_from(parent: SpecFactory) -> Callable[[SpecFactory], SpecFactory]:
    """Mark a factory as building a node wired *after* ``parent``'s node.

    ``factories`` all hang directly off the analysis source, which is one flat
    level.  Some analysis nodes consume another node's *output* instead:
    ``ContactFrequencySummary`` and ``ContactBarcodePlot`` both read the
    ``ProLIFContactsCSVFile`` that ``ProteinLigandContacts`` writes.  Marking
    them here lets :func:`~amberscope.injection.inject.inject_analysis` wire a
    second level without widening :data:`SpecFactory`, which every user-defined
    factory implements.

    The marker is set as a ``derives_from`` attribute **on the factory itself**,
    for the same two reasons :func:`requires` does it that way: spec composition
    de-duplicates factories by identity, and module-level factories pickle by
    reference, so a wrapper would break checkpointing.

    A derived factory keeps its own :func:`requires` marker.  Give it the same
    capabilities as its parent so both are gated out of an incompatible
    environment together -- the injector skips a derived factory whose parent
    produced no node, but recording the skip against its own requirements makes
    ``InjectionResult.skipped`` read correctly.

    Parameters
    ----------
    parent : SpecFactory
        The factory whose node this one is wired after.  Must appear in the same
        spec's ``factories``.

    Returns
    -------
    Callable[[SpecFactory], SpecFactory]
        Decorator returning the *same* factory object, now marked.

    Examples
    --------
    >>> def _parent(spec, wnid, target): ...
    >>> @derives_from(_parent)
    ... def _child(spec, wnid, target): ...
    >>> derived_parent(_child) is _parent
    True
    """

    def decorate(factory: SpecFactory) -> SpecFactory:
        factory.derives_from = parent  # type: ignore[attr-defined]
        return factory

    return decorate


def derived_parent(factory: Callable[..., object]) -> Optional[SpecFactory]:
    """Return the factory ``factory`` is wired after, or ``None`` when unmarked.

    Parameters
    ----------
    factory : Callable
        A spec factory, marked with :func:`derives_from` or not.

    Returns
    -------
    SpecFactory or None
        ``None`` means the factory hangs directly off the analysis source.
    """
    return getattr(factory, "derives_from", None)


def attaches_to_target(factory: SpecFactory) -> SpecFactory:
    """Mark ``factory`` as hanging off the *target node*, not the analysis source.

    Almost every factory consumes a trajectory, so for a lambda target it is wired after
    the :class:`~amberscope.worknodes.stateslice.ScopeStateSlice` that resolves one window.
    A few consume something the target itself emits and the slice does not forward -- the
    replica-exchange family reads ``Remlog``, which ``ScopeStateSlice`` does not carry.

    Such a factory is also *per target*, not per ``(target, window)``: one ``LambdaMDRun``
    writes one remlog regardless of how many windows are sliced out of it, so building one
    node per window would run identical work ``len(states)`` times.

    This is a **marker, not a fourth tuple.**  ``AnalysisSpec``'s own notes warn against
    adding tiers, and a tuple would mean touching ``__or__``, ``__len__``,
    ``bound_factories`` and all three ``*_factories_for`` splitters; attachment level is a
    property of a factory, not a new level of the graph.

    Like :func:`requires` and :func:`derives_from`, the marker is set as an attribute on
    the **unwrapped** function: ``__or__`` de-duplicates by identity, and module-level
    factories pickle by reference for checkpointing.

    Examples
    --------
    >>> @attaches_to_target
    ... def _remlog(spec, wnid, target):
    ...     ...
    >>> is_target_attached(_remlog)
    True
    """
    factory.attaches_to_target = True  # type: ignore[attr-defined]
    return factory


def is_target_attached(factory: Callable[..., object]) -> bool:
    """Whether ``factory`` -- or the factory it derives from -- hangs off the target node.

    **A derived factory inherits its parent's attachment level.**  Only the head of a
    derived chain is marked; its children follow.  This mirrors the existing rule that a
    derived factory carries its parent's ``requires`` set, and it is what keeps the two
    from ever being wired to different sources -- a child hanging off a slice while its
    parent hangs off the target would be unschedulable.
    """
    if getattr(factory, "attaches_to_target", False):
        return True
    parent = derived_parent(factory)
    # Recurse rather than reading the parent's attribute directly. Today `__post_init__`
    # caps chains at two levels so the difference is unreachable, but the class notes
    # propose collapsing to a single `factories` tuple with per-entry markers -- under which
    # a grandchild would report False, be partitioned into the slice-attached set, fail to
    # find a parent that was built in the target chain, and be dropped silently.
    return bool(parent is not None and is_target_attached(parent))


def per_ligand(factory: SpecFactory) -> SpecFactory:
    """Mark ``factory`` as scoped to *one ligand*, to be built once per ligand.

    A dual-topology RBFE edge carries two transforming ligands in one trajectory.
    Every analysis that reads ``ligand_selection`` describes one of them, so it must
    run twice; ``_protein_rmsd`` and the replica-exchange family describe the system
    and must not.

    Like :func:`requires`, :func:`derives_from` and :func:`attaches_to_target`, this
    is a **marker on the unwrapped function**, not a fourth tuple: ``__or__``
    de-duplicates by identity, module-level factories pickle by reference for
    checkpointing, and ``__len__`` must keep describing one chain.

    Examples
    --------
    >>> @per_ligand
    ... def _example(spec, wnid, target): ...
    >>> is_per_ligand(_example)
    True
    """
    factory.per_ligand = True  # type: ignore[attr-defined]
    return factory


def is_per_ligand(factory: Callable[..., object]) -> bool:
    """Whether ``factory`` -- or the factory it derives from -- is ligand-scoped.

    **A derived factory inherits its parent's ligand scope**, so only the head of a
    chain is marked, exactly as with :func:`is_target_attached`.  If
    ``ProteinLigandContacts`` runs once per ligand then so must the contact-frequency
    table and the barcode plot built from its output; leaving them shared would give
    both ligands one summary of whichever contacts table arrived.
    """
    if getattr(factory, "per_ligand", False):
        return True
    parent = derived_parent(factory)
    return bool(parent is not None and is_per_ligand(parent))


@dataclass(frozen=True)
class LigandTarget:
    """One ligand of a multi-ligand analysis: what to select, and what to call it.

    Attributes
    ----------
    label : str
        Filename and metric-name component, e.g. ``"lig1"``.  Validated by
        ``amberstudio``'s ``validate_analysis_label``: **alphanumerics and ``-`` only**,
        so it can contain neither the ``@`` separator nor ``_``.  Both exclusions are
        what make the label round-trip exactly through a filename -- ``_`` because the
        label precedes the sysname slot, so a reader stops at the first one and
        ``lig_1``/``lig_2`` would collapse to the same metric and be pooled.
    selection : str
        An **MDAnalysis** selection, e.g. ``"resid 1"``.  Note this is not an Amber
        mask: ``FlowRBFEOptProduction`` places its two ligands at ``:1``/``:2``, but
        passing ``":1"`` here selects no atoms.
    binding_site_selection : str, optional
        Defaults to ``"(byres (protein and around 5 (<selection>))) and not name H*"``
        -- the shipped default rewritten around this ligand rather than around
        ``resname LIG``: the heavy atoms of every protein residue with an atom within
        5 angstrom of the ligand.

    Examples
    --------
    >>> LigandTarget(label="lig1", selection="resid 1").binding_site_for()
    '(byres (protein and around 5 (resid 1))) and not name H*'
    """

    label: str
    selection: str
    binding_site_selection: Optional[str] = None

    def __post_init__(self) -> None:
        validate_analysis_label(self.label)
        if not self.selection:
            raise ValueError(f"LigandTarget.selection must be a non-empty selection. Got: {self.selection!r}")

    def binding_site_for(self) -> str:
        """Return the binding-site selection to use for this ligand."""
        if self.binding_site_selection is not None:
            return self.binding_site_selection
        return f"(byres (protein and around 5 ({self.selection}))) and not name H*"


def _split_by_env(
    factories: tuple[SpecFactory, ...],
    env: Optional[str],
) -> tuple[tuple[SpecFactory, ...], tuple[tuple[SpecFactory, frozenset[str]], ...]]:
    """Partition ``factories`` into ``(kept, [(skipped, missing), ...])`` for ``env``."""
    kept: list[SpecFactory] = []
    skipped: list[tuple[SpecFactory, frozenset[str]]] = []
    for factory in factories:
        missing = missing_capabilities(factory, env)
        if missing:
            skipped.append((factory, missing))
        else:
            kept.append(factory)
    return tuple(kept), tuple(skipped)


def _block_kwargs(spec: "AnalysisSpec") -> dict[str, Any]:
    """Shared block-averaging keyword arguments.

    ``Any`` rather than ``object``: this is splatted into constructors that type
    each of these four parameters precisely, and ``dict[str, object]`` would make
    every such call an ``arg-type`` error.
    """
    return {
        "block_average": spec.block_average,
        "n_blocks": spec.block_n_blocks,
        "block_size": spec.block_size,
        "confidence_level": spec.block_confidence_level,
    }


# --------------------------------------------------------------------- amberstudio


@per_ligand
@requires("ligand")
def _ligand_rmsd(spec: "AnalysisSpec", wnid: str, target: TargetNode) -> BaseWorkNode:
    del target
    return LigandRMSD(
        wnid,
        # Heavy atoms, fitted on themselves: the ligand's internal shape.  Hydrogens are
        # left out because methyl and hydroxyl rotation would otherwise dominate.
        ligand_selection=f"({spec.effective_ligand_selection}) and not name H*",
        fit_selection=None,
        reference_frame=0,
        analysis_label=spec.analysis_label,
        logger=spec.logger,
        **_block_kwargs(spec),
    )


@per_ligand
@requires("protein", "ligand")
def _ligand_pose_rmsd(spec: "AnalysisSpec", wnid: str, target: TargetNode) -> BaseWorkNode:
    del target
    from amberscope.worknodes.analysis.poses import ScopeLigandPoseRMSD

    return ScopeLigandPoseRMSD(
        wnid,
        ligand_selection=f"({spec.effective_ligand_selection}) and not name H*",
        fit_selection=spec.protein_rmsd_mask,
        reference_frame=0,
        analysis_label=spec.analysis_label,
        logger=spec.logger,
        **_block_kwargs(spec),
    )


@requires("protein")
def _protein_rmsd(spec: "AnalysisSpec", wnid: str, target: TargetNode) -> BaseWorkNode:
    del target
    return ProteinRMSD(
        wnid,
        mask=spec.protein_rmsd_mask,
        fit_selection=spec.protein_rmsd_mask,
        reference_frame=0,
        logger=spec.logger,
        **_block_kwargs(spec),
    )


@per_ligand
@requires("protein", "ligand")
def _binding_site_rmsd(spec: "AnalysisSpec", wnid: str, target: TargetNode) -> BaseWorkNode:
    del target
    return BindingSiteRMSD(
        wnid,
        selection=spec.effective_binding_site_selection,
        fit_selection=spec.protein_rmsd_mask,
        reference_frame=0,
        analysis_label=spec.analysis_label,
        logger=spec.logger,
        **_block_kwargs(spec),
    )


@per_ligand
@requires("protein", "ligand")
def _binding_site_rmsf(spec: "AnalysisSpec", wnid: str, target: TargetNode) -> BaseWorkNode:
    del target
    return BindingSiteRMSF(
        wnid,
        mask=spec.effective_binding_site_selection,
        fit_selection=spec.protein_rmsd_mask,
        by_residue=True,
        analysis_label=spec.analysis_label,
        logger=spec.logger,
        **_block_kwargs(spec),
    )


@per_ligand
@requires("protein", "ligand")
def _hbonds(spec: "AnalysisSpec", wnid: str, target: TargetNode) -> BaseWorkNode:
    del target
    return ProteinLigandHBondAnalysis(
        wnid,
        protein_selection=spec.protein_selection,
        ligand_selection=spec.effective_ligand_selection,
        start=None,
        stop=None,
        step=1,
        d_a_cutoff=3.5,
        d_h_a_angle_cutoff=150.0,
        analysis_label=spec.analysis_label,
        logger=spec.logger,
        **_block_kwargs(spec),
    )


# --------------------------------------------------------------------- amberscope
# Imported lazily inside the factories: `prolif` / `plotly` are required
# dependencies, but keeping the import at factory scope means a force-install
# missing them still leaves `AnalysisSpec` usable for specs that never build
# those nodes.


@per_ligand
@requires("protein", "ligand")
def _contacts(spec: "AnalysisSpec", wnid: str, target: TargetNode) -> BaseWorkNode:
    del target
    from amberscope.worknodes.analysis.prolifcontacts import ProteinLigandContacts

    return ProteinLigandContacts(
        wnid,
        ligand_selection=spec.effective_ligand_selection,
        protein_selection=spec.protein_selection,
        interactions=None,
        start=None,
        stop=None,
        step=spec.contacts_step,
        compute=ResourceRequest(cores=spec.contacts_cores),
        parallel_strategy=spec.contacts_parallel_strategy,
        write_lignetwork_html=True,
        lignetwork_kind="aggregate",
        lignetwork_threshold=0.30,
        analysis_label=spec.analysis_label,
        logger=spec.logger,
    )


@requires("protein", "ligand")
@derives_from(_contacts)
def _contact_frequency(spec: "AnalysisSpec", wnid: str, target: TargetNode) -> BaseWorkNode:
    del target
    from amberscope.worknodes.analysis.contactsummary import ContactFrequencySummary

    return ContactFrequencySummary(
        wnid,
        min_occupancy=spec.contacts_min_occupancy,
        top_n=None,
        analysis_label=spec.analysis_label,
        logger=spec.logger,
        **_block_kwargs(spec),
    )


@requires("protein", "ligand")
@derives_from(_contacts)
def _contact_barcode(spec: "AnalysisSpec", wnid: str, target: TargetNode) -> BaseWorkNode:
    del target
    from amberscope.worknodes.analysis.contactsummary import ContactBarcodePlot

    return ContactBarcodePlot(
        wnid,
        top_n=spec.contacts_barcode_top_n,
        min_occupancy=spec.contacts_min_occupancy,
        analysis_label=spec.analysis_label,
        logger=spec.logger,
    )


@per_ligand
@requires("protein", "ligand")
def _salt_bridges(spec: "AnalysisSpec", wnid: str, target: TargetNode) -> BaseWorkNode:
    del target
    from amberscope.worknodes.analysis.bridges import ProteinLigandSaltBridgeAnalysis

    return ProteinLigandSaltBridgeAnalysis(
        wnid,
        ligand_positive_selection=f"{spec.effective_ligand_selection} and name N*",
        ligand_negative_selection=f"{spec.effective_ligand_selection} and (name O* or name S*)",
        start=None,
        stop=None,
        step=spec.contacts_step,
        analysis_label=spec.analysis_label,
        logger=spec.logger,
    )


@per_ligand
@requires("protein", "ligand", "water")
def _water_bridges(spec: "AnalysisSpec", wnid: str, target: TargetNode) -> BaseWorkNode:
    del target
    from amberscope.worknodes.analysis.bridges import ProteinLigandWaterBridgeAnalysis

    return ProteinLigandWaterBridgeAnalysis(
        wnid,
        ligand_selection=spec.effective_ligand_selection,
        protein_selection=spec.protein_selection,
        water_selection=spec.water_selection,
        ligand_distance_cutoff=3.5,
        protein_distance_cutoff=3.5,
        start=None,
        stop=None,
        step=spec.contacts_step,
        analysis_label=spec.analysis_label,
        logger=spec.logger,
    )


@per_ligand
@requires("ligand")
def _dihedrals(spec: "AnalysisSpec", wnid: str, target: TargetNode) -> BaseWorkNode:
    del target
    from amberscope.worknodes.analysis.dihedrals import LigandRotatableBondDihedrals

    return LigandRotatableBondDihedrals(
        wnid,
        ligand_selection=spec.effective_ligand_selection,
        start=None,
        stop=None,
        step=1,
        analysis_label=spec.analysis_label,
        logger=spec.logger,
    )


# ------------------------------------------------- replica-exchange factories
#
# None of these carries a `@requires` marker, deliberately. The capability vocabulary is
# physical components -- protein, ligand, water -- and "the run wrote a remlog" is not one
# of those. An unmarked factory reports `frozenset()` and so passes every environment,
# which is correct: a REMD ladder is worth diagnosing on a binder leg exactly as much as
# on a complex leg. The gate that *does* apply is a selector one: only an exchange-enabled
# `LambdaMDRun` emits a `Remlog` at all. See `selectors.exchange_trials`.


@attaches_to_target
def _rem_replay(spec: "AnalysisSpec", wnid: str, target: TargetNode) -> BaseWorkNode:
    del spec, target
    from amberscope.worknodes.rem import ScopeREMWalkerTrajectory

    return ScopeREMWalkerTrajectory(wnid)


@derives_from(_rem_replay)
def _rem_diffusion(spec: "AnalysisSpec", wnid: str, target: TargetNode) -> BaseWorkNode:
    del spec, target
    from amberscope.worknodes.rem import ScopeREMWalkerDiffusion

    return ScopeREMWalkerDiffusion(wnid)


@derives_from(_rem_replay)
def _rem_occupancy(spec: "AnalysisSpec", wnid: str, target: TargetNode) -> BaseWorkNode:
    del spec, target
    from amberscope.worknodes.rem import ScopeREMOccupancy

    return ScopeREMOccupancy(wnid)


@derives_from(_rem_replay)
def _rem_acceptance(spec: "AnalysisSpec", wnid: str, target: TargetNode) -> BaseWorkNode:
    del spec, target
    from amberscope.worknodes.rem import ScopeREMExchangeAcceptance

    return ScopeREMExchangeAcceptance(wnid)


@derives_from(_rem_replay)
def _rem_flux(spec: "AnalysisSpec", wnid: str, target: TargetNode) -> BaseWorkNode:
    del target
    from amberscope.worknodes.rem import ScopeREMExchangeFlux

    return ScopeREMExchangeFlux(wnid, exchange_interval=spec.rem_exchange_interval)


@derives_from(_rem_replay)
def _rem_replica_flow(spec: "AnalysisSpec", wnid: str, target: TargetNode) -> BaseWorkNode:
    del target
    from amberscope.worknodes.rem import ScopeREMReplicaFlow

    return ScopeREMReplicaFlow(wnid, exchange_interval=spec.rem_exchange_interval)


@derives_from(_rem_replay)
def _rem_round_trips(spec: "AnalysisSpec", wnid: str, target: TargetNode) -> BaseWorkNode:
    del target
    from amberscope.worknodes.rem import ScopeREMRoundTrips

    return ScopeREMRoundTrips(wnid, exchange_interval=spec.rem_exchange_interval)


@derives_from(_rem_replay)
def _rem_convergence(spec: "AnalysisSpec", wnid: str, target: TargetNode) -> BaseWorkNode:
    del target
    from amberscope.worknodes.rem import ScopeREMConvergence

    return ScopeREMConvergence(wnid, n_blocks=spec.rem_blocks, exchange_interval=spec.rem_exchange_interval)


@derives_from(_rem_replay)
def _rem_drift(spec: "AnalysisSpec", wnid: str, target: TargetNode) -> BaseWorkNode:
    del target
    from amberscope.worknodes.rem import ScopeREMWalkerDrift

    return ScopeREMWalkerDrift(wnid, exchange_interval=spec.rem_exchange_interval)


@derives_from(_rem_replay)
def _rem_summary(spec: "AnalysisSpec", wnid: str, target: TargetNode) -> BaseWorkNode:
    del target
    from amberscope.worknodes.rem import ScopeREMSummary

    return ScopeREMSummary(wnid, exchange_interval=spec.rem_exchange_interval)


@attaches_to_target
def _rem_report(spec: "AnalysisSpec", wnid: str, target: TargetNode) -> BaseWorkNode:
    del target
    from amberscope.worknodes.rem import ScopeREMReport

    return ScopeREMReport(wnid, label=spec.window_label)


@requires("protein", "ligand")
def _report(spec: "AnalysisSpec", wnid: str, target: TargetNode) -> BaseWorkNode:
    del target
    from amberscope.worknodes.analysis.report import AnalysisHTMLReport

    return AnalysisHTMLReport(
        wnid,
        label=spec.window_label,
        torsion_bin_width_deg=spec.torsion_bin_width_deg,
        logger=spec.logger,
    )


@dataclass(frozen=True)
class AnalysisSpec:
    """Immutable description of one analysis subgraph.

    Parameters
    ----------
    factories : tuple[SpecFactory, ...]
        Node factories wired directly off the analysis source.
    derived_factories : tuple[SpecFactory, ...]
        Node factories wired after *one specific* node from ``factories`` -- the
        one built by the factory named in their :func:`derives_from` marker.
        This is the second level of the analysis subgraph, for nodes that read
        another node's output rather than the trajectory.  A derived factory
        whose parent is absent from ``factories`` (or was gated out by the
        environment) is skipped.
    terminal_factories : tuple[SpecFactory, ...]
        Node factories wired *after* every node from ``factories`` and
        ``derived_factories``.
    ligand_selection, protein_selection, binding_site_selection : str
        MDAnalysis selection strings shared by every factory.  The ligand RMSD uses
        the heavy atoms of ``ligand_selection`` fitted on themselves, so it measures
        the ligand's internal shape and not its position in the pocket.  The binding
        site is chosen once, on the reference frame, as whole residues: the heavy
        atoms of every protein residue with an atom within 5 angstrom of the ligand.
    protein_rmsd_mask : str
        Selection used both as the protein RMSD mask and as the fit selection.
    water_selection : str
        Water selection used by the water-bridge analysis.
    block_average, block_n_blocks, block_size, block_confidence_level
        Block-averaging configuration forwarded to every block-aware node.
    contacts_step, contacts_cores, contacts_parallel_strategy, contacts_min_occupancy
        ProLIF contact-analysis knobs.  ``contacts_step`` is the frame stride of the
        contact fingerprint and of the salt- and water-bridge analyses; the default
        of 1 analyses every stored frame, which takes about 0.4 s per frame for a
        4,600-atom protein on 4 cores.  Raise it only for trajectories with thousands
        of frames: an occupancy is a fraction of the *analysed* frames, so a stride
        that leaves a handful of them leaves a handful of possible values.
        ``contacts_cores`` is the scheduler core
        request of the ProLIF node (``compute=ResourceRequest(cores=...)``) and its
        worker count.
    contacts_barcode_top_n : int
        How many contacts the barcode heatmap keeps, ranked by occupancy.
    torsion_bin_width_deg : float
        Dihedral histogram bin width used by the HTML report.
    logger : str or bool
        Logger selector forwarded to every node.
    window_label : str, optional
        Filename component identifying the ``(target, window)`` a factory is being
        built for.  Set by :func:`~amberscope.injection.inject.inject_analysis`, not
        by callers.

    Notes
    -----
    **Two levels is the intended ceiling, not a step toward N.**  ``factories`` and
    ``derived_factories`` cover "reads the trajectory" and "reads another node's
    output", which is every analysis shape amberscope has.  A third level should not
    be added as a third tuple: collapse to a single ``factories`` tuple whose entries
    each carry an optional :func:`derives_from`, and have the injector build the nodes
    in topological order of that marker.  That version is *less* code than this one --
    the three ``*_factories_for`` splitters become one -- so the only reason not to
    write it now is that nothing needs it.

    Examples
    --------
    >>> spec = AnalysisSpec.rmsd() | AnalysisSpec.hbonds()
    >>> len(spec.factories)
    5
    >>> AnalysisSpec.rmsd(ligand_selection="resname UNL").ligand_selection
    'resname UNL'
    """

    factories: tuple[SpecFactory, ...] = field(default=())
    derived_factories: tuple[SpecFactory, ...] = field(default=())
    terminal_factories: tuple[SpecFactory, ...] = field(default=())

    ligand_selection: str = "resname LIG"
    protein_selection: str = "protein"
    binding_site_selection: str = "(byres (protein and around 5 (resname LIG))) and not name H*"
    protein_rmsd_mask: str = "protein and backbone"
    water_selection: str = "resname WAT HOH H2O TIP3 TIP4 TIP5 SOL"

    block_average: bool = False
    block_n_blocks: Optional[int] = None
    block_size: Optional[int] = None
    block_confidence_level: float = 0.95

    contacts_step: int = 1
    contacts_cores: int = 4
    contacts_parallel_strategy: Literal["chunk", "queue"] = "queue"
    contacts_min_occupancy: float = 0.10
    contacts_barcode_top_n: int = 20

    torsion_bin_width_deg: float = 20.0

    #: Time between exchange attempts, for the replica-exchange factories. Left at 1.0,
    #: rates are reported per exchange attempt. The physical interval is derivable from the
    #: mdin `numexchg`/`nstlim`, which `LambdaMDRun` knows but does not stamp on the
    #: `Remlog`, so it cannot be discovered downstream.
    rem_exchange_interval: float = 1.0
    #: Contiguous blocks for the replica-exchange convergence check. Direction labels reset
    #: at each block boundary, so more blocks means noisier per-block profiles.
    rem_blocks: int = 2

    logger: Union[str, bool] = "file"

    #: Set by `inject_analysis` per (target, window) via `dataclasses.replace`, never
    #: by the caller. Factories that write one file per window read it so their outputs
    #: do not collide: `flow.leaf` copies every input artifact into a single directory,
    #: so two windows resolving to the same filename lose one of the two reports.
    window_label: Optional[str] = None

    #: Set by `inject_analysis` per (target, window, ligand), the same way and for the
    #: same reason as `window_label` -- never by the caller, who passes the *list* to
    #: `inject_analysis(ligands=...)` instead. A spec describes ONE chain (`__len__`
    #: says so); a list of ligands here would make it describe N and would falsify
    #: `__len__` and all three `*_factories_for` counts.
    ligand: Optional[LigandTarget] = None

    def __post_init__(self) -> None:
        if not 0.0 < self.block_confidence_level < 1.0:
            raise ValueError(f"block_confidence_level must be within (0, 1). Got: {self.block_confidence_level}")
        if self.contacts_step < 1:
            raise ValueError(f"contacts_step must be >= 1. Got: {self.contacts_step}")
        if not 0.0 <= self.contacts_min_occupancy <= 1.0:
            raise ValueError(f"contacts_min_occupancy must be within [0, 1]. Got: {self.contacts_min_occupancy}")
        if self.contacts_barcode_top_n < 1:
            raise ValueError(f"contacts_barcode_top_n must be >= 1. Got: {self.contacts_barcode_top_n}")
        if self.rem_exchange_interval <= 0:
            raise ValueError(f"rem_exchange_interval must be > 0. Got: {self.rem_exchange_interval}")
        if self.rem_blocks < 2:
            raise ValueError(f"rem_blocks must be >= 2. Got: {self.rem_blocks}")
        # A derived factory whose parent is missing would silently build nothing at
        # injection time. Catching it here points at the spec that is actually wrong.
        for factory in self.derived_factories:
            parent = derived_parent(factory)
            if parent is None:
                raise ValueError(
                    f"`derived_factories` entry {getattr(factory, '__name__', factory)!r} is not marked "
                    "with `@derives_from(...)`; the injector would have no node to wire it after."
                )
            if parent not in self.factories:
                raise ValueError(
                    f"`derived_factories` entry {getattr(factory, '__name__', factory)!r} derives from "
                    f"{getattr(parent, '__name__', parent)!r}, which is absent from `factories`."
                )
            # A child hanging off a slice while its parent hangs off the target would be
            # unschedulable, so the two must agree. `is_target_attached` already makes a
            # child inherit its parent, which means this can only fail if a child is marked
            # explicitly and its parent is not -- i.e. someone marked the wrong end.
            if getattr(factory, "attaches_to_target", False) and not is_target_attached(parent):
                raise ValueError(
                    f"`derived_factories` entry {getattr(factory, '__name__', factory)!r} is marked "
                    "`@attaches_to_target` but its parent is not. Mark the head of the chain; "
                    "children inherit their parent's attachment."
                )
            # Same rule for ligand scope, and the same failure mode: a per-ligand child of
            # a shared parent would be built once per ligand off a single parent node,
            # so both ligands' children would summarize the same ligand's table.
            if getattr(factory, "per_ligand", False) and not is_per_ligand(parent):
                raise ValueError(
                    f"`derived_factories` entry {getattr(factory, '__name__', factory)!r} is marked "
                    "`@per_ligand` but its parent is not. Mark the head of the chain; "
                    "children inherit their parent's ligand scope."
                )

    # ------------------------------------------------- resolved ligand parameters

    @property
    def effective_ligand_selection(self) -> str:
        """The ligand selection this chain should use.

        The per-ligand override when the injector has bound one, else the shared
        ``ligand_selection``.  Factories read this rather than branching on
        ``self.ligand``, so single- and multi-ligand injection are one code path.
        """
        return self.ligand.selection if self.ligand is not None else self.ligand_selection

    @property
    def effective_binding_site_selection(self) -> str:
        """The binding-site selection this chain should use."""
        if self.ligand is None:
            return self.binding_site_selection
        return self.ligand.binding_site_for()

    @property
    def analysis_label(self) -> Optional[str]:
        """The per-instance label the worknodes should stamp on their outputs."""
        return self.ligand.label if self.ligand is not None else None

    # ------------------------------------------------------------- composition

    def __or__(self, other: "AnalysisSpec") -> "AnalysisSpec":
        """Merge two specs; ``self``'s shared parameters win on conflict."""
        if not isinstance(other, AnalysisSpec):
            raise TypeError(f"Cannot combine AnalysisSpec with {type(other).__name__}.")
        merged_factories = self.factories + tuple(f for f in other.factories if f not in self.factories)
        merged_derived = self.derived_factories + tuple(
            f for f in other.derived_factories if f not in self.derived_factories
        )
        merged_terminals = self.terminal_factories + tuple(
            f for f in other.terminal_factories if f not in self.terminal_factories
        )
        return replace(
            self,
            factories=merged_factories,
            derived_factories=merged_derived,
            terminal_factories=merged_terminals,
        )

    def __len__(self) -> int:
        """Number of nodes one chain of this spec creates."""
        return len(self.factories) + len(self.derived_factories) + len(self.terminal_factories)

    def bound_factories(self) -> tuple[BoundFactory, ...]:
        """Return ``factories`` as ``Callable[[str, TargetNode], BaseWorkNode]``."""
        return tuple(partial(factory, self) for factory in self.factories)

    def bound_derived_factories(self) -> tuple[BoundFactory, ...]:
        """Return ``derived_factories`` as ``Callable[[str, TargetNode], BaseWorkNode]``."""
        return tuple(partial(factory, self) for factory in self.derived_factories)

    def bound_terminal_factories(self) -> tuple[BoundFactory, ...]:
        """Return ``terminal_factories`` as ``Callable[[str, TargetNode], BaseWorkNode]``."""
        return tuple(partial(factory, self) for factory in self.terminal_factories)

    # ------------------------------------------------------------ env gating

    def factories_for(
        self, env: Optional[str]
    ) -> tuple[tuple[SpecFactory, ...], tuple[tuple[SpecFactory, frozenset[str]], ...]]:
        """Split :attr:`factories` into the ones ``env`` can run and the ones it cannot.

        Parameters
        ----------
        env : str or None
            Environment label, typically ``TargetNode.env``.  ``None`` -- or an
            environment absent from
            :data:`~amberscope.injection.selectors.ENV_CAPABILITIES` -- keeps
            every factory.

        Returns
        -------
        tuple[tuple[SpecFactory, ...], tuple[tuple[SpecFactory, frozenset[str]], ...]]
            ``(kept, skipped)``, where each ``skipped`` entry pairs the factory
            with the capabilities the environment does not provide.

        Examples
        --------
        >>> kept, skipped = AnalysisSpec.default().factories_for("binder")
        >>> len(kept), len(skipped)
        (1, 5)
        >>> len(AnalysisSpec.default().factories_for("complex")[0])
        6
        """
        return _split_by_env(self.factories, env)

    def derived_factories_for(
        self, env: Optional[str]
    ) -> tuple[tuple[SpecFactory, ...], tuple[tuple[SpecFactory, frozenset[str]], ...]]:
        """Split :attr:`derived_factories` the way :meth:`factories_for` splits ``factories``.

        Gating is by the derived factory's *own* :func:`requires` marker.  Giving
        it the same capabilities as its parent -- as both contact factories do --
        makes the two drop out of an incompatible environment together, so the
        injector never has to skip a derived factory for a missing parent.

        Parameters
        ----------
        env : str or None
            Environment label, typically ``TargetNode.env``.

        Returns
        -------
        tuple[tuple[SpecFactory, ...], tuple[tuple[SpecFactory, frozenset[str]], ...]]
            ``(kept, skipped)``.

        Examples
        --------
        >>> kept, skipped = AnalysisSpec.default().derived_factories_for("binder")
        >>> len(kept), len(skipped)
        (0, 2)
        >>> len(AnalysisSpec.default().derived_factories_for("complex")[0])
        2
        """
        return _split_by_env(self.derived_factories, env)

    def terminal_factories_for(
        self, env: Optional[str]
    ) -> tuple[tuple[SpecFactory, ...], tuple[tuple[SpecFactory, frozenset[str]], ...]]:
        """Split :attr:`terminal_factories` the way :meth:`factories_for` splits ``factories``.

        Parameters
        ----------
        env : str or None
            Environment label, typically ``TargetNode.env``.

        Returns
        -------
        tuple[tuple[SpecFactory, ...], tuple[tuple[SpecFactory, frozenset[str]], ...]]
            ``(kept, skipped)``.
        """
        return _split_by_env(self.terminal_factories, env)

    # ----------------------------------------------------------------- presets

    @classmethod
    def rmsd(cls, **kwargs) -> "AnalysisSpec":
        """Ligand, ligand-pose, protein, and binding-site RMSD (4 nodes).

        The ligand RMSD is fitted on the ligand and reports its internal shape; the
        pose RMSD is fitted on the protein and reports where the ligand sits.
        """
        return cls(factories=(_ligand_rmsd, _ligand_pose_rmsd, _protein_rmsd, _binding_site_rmsd), **kwargs)

    @classmethod
    def ligand_rmsd(cls, **kwargs) -> "AnalysisSpec":
        """Ligand RMSD only (1 node). Runs in every environment holding a ligand."""
        return cls(factories=(_ligand_rmsd,), **kwargs)

    @classmethod
    def protein_rmsd(cls, **kwargs) -> "AnalysisSpec":
        """Protein backbone RMSD only (1 node). Needs a protein."""
        return cls(factories=(_protein_rmsd,), **kwargs)

    @classmethod
    def binding_site_rmsd(cls, **kwargs) -> "AnalysisSpec":
        """Binding-site RMSD only (1 node). Needs both a protein and a ligand."""
        return cls(factories=(_binding_site_rmsd,), **kwargs)

    @classmethod
    def rmsf(cls, **kwargs) -> "AnalysisSpec":
        """Per-residue binding-site RMSF (1 node)."""
        return cls(factories=(_binding_site_rmsf,), **kwargs)

    @classmethod
    def hbonds(cls, **kwargs) -> "AnalysisSpec":
        """Protein-ligand hydrogen bonds (1 node)."""
        return cls(factories=(_hbonds,), **kwargs)

    @classmethod
    def contacts(cls, **kwargs) -> "AnalysisSpec":
        """ProLIF protein-ligand contacts: 1 node plus 2 derived (3 total).

        ``ContactFrequencySummary`` and ``ContactBarcodePlot`` read the contact
        table rather than the trajectory, so they are wired as
        :attr:`derived_factories` off ``ProteinLigandContacts``.  Without them
        ``AnalysisHTMLReport`` renders its three contact cards as placeholders
        and their CSV/PNG outputs never reach ``ScopeS3AnalysisBackup``.

        Requires the ``prolif`` and ``matplotlib`` extras.
        """
        return cls(
            factories=(_contacts,),
            derived_factories=(_contact_frequency, _contact_barcode),
            **kwargs,
        )

    @classmethod
    def bridges(cls, **kwargs) -> "AnalysisSpec":
        """Salt-bridge and water-bridge analyses (2 nodes)."""
        return cls(factories=(_salt_bridges, _water_bridges), **kwargs)

    @classmethod
    def dihedrals(cls, **kwargs) -> "AnalysisSpec":
        """Ligand rotatable-bond dihedrals (1 node)."""
        return cls(factories=(_dihedrals,), **kwargs)

    @classmethod
    def report(cls, **kwargs) -> "AnalysisSpec":
        """Fan-in HTML report (1 terminal node). Requires the ``plotly`` extra.

        ``AnalysisHTMLReport`` renders whatever arrives and degrades every card
        it has no data for to a placeholder, so this preset composes with any
        spec.  Combine it with a richer one for a fuller dashboard::

            AnalysisSpec.default() | AnalysisSpec.report()

        It stays out of :meth:`default` so the lean preset costs no extra
        terminal node per ``(target, window)`` and does not make ``plotly`` a
        hard requirement of the default path.
        """
        return cls(terminal_factories=(_report,), **kwargs)

    @classmethod
    def rem(cls, **kwargs) -> "AnalysisSpec":
        """Replica-exchange walker diffusion: 1 node plus 9 derived, plus 1 terminal.

        Diagnoses whether the H-REMD ladder is mixing -- a run can produce clean RMSD,
        contact and H-bond analysis while the ladder has a diffusion bottleneck that
        quietly invalidates the free energy.

        Every factory here hangs off the **target node**, not off a
        :class:`~amberscope.worknodes.stateslice.ScopeStateSlice`: the input is ``Remlog``,
        which the slice does not forward, and one ``LambdaMDRun`` writes one remlog no
        matter how many windows are sliced out of it.  So this preset builds ``1 + 9 + 1``
        nodes per *target*, not per ``(target, window)``.

        Deliberately **not** part of :meth:`default`.  It only applies to exchange-enabled
        runs, and a default ABFE production run already injects 80 nodes.  Compose it:

        >>> spec = AnalysisSpec.default() | AnalysisSpec.rem()   # doctest: +SKIP

        Pair it with :func:`~amberscope.injection.selectors.exchange_trials`, which drops
        targets that ran without exchange and therefore emit no remlog at all.
        """
        return cls(
            factories=(_rem_replay,),
            derived_factories=(
                _rem_diffusion,
                _rem_occupancy,
                _rem_acceptance,
                _rem_flux,
                _rem_replica_flow,
                _rem_round_trips,
                _rem_convergence,
                _rem_drift,
                _rem_summary,
            ),
            terminal_factories=(_rem_report,),
            **kwargs,
        )

    @classmethod
    def default(cls, **kwargs) -> "AnalysisSpec":
        """The lean default: RMSD (4) + contacts (1 + 2 derived) + hydrogen bonds (1).

        Kept small on purpose.  ``FlowABFEProduction`` with the shipped defaults
        has 4 complex + 2 binder production trials.  With
        ``states=("first", "last")`` and ``inject_analysis``'s default
        ``enforce_env=True``, the complex leg keeps all 6 factories *and* both
        derived contact factories, while the ligand-only binder leg keeps only
        ``_ligand_rmsd``, so this is
        ``4 x 2 x (1 slice + 6 analysis + 2 derived) + 2 x 2 x (1 slice + 1 analysis) = 80``
        new nodes.

        The two derived nodes are what give ``AnalysisSpec.report()`` real
        contact-occupancy cards instead of placeholders, and what puts the
        contact summary CSVs and the barcode PNG in front of
        ``ScopeS3AnalysisBackup``.
        """
        return cls(
            factories=(_ligand_rmsd, _ligand_pose_rmsd, _protein_rmsd, _binding_site_rmsd, _contacts, _hbonds),
            derived_factories=(_contact_frequency, _contact_barcode),
            **kwargs,
        )
