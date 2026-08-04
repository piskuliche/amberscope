"""Declarative description of the analysis subgraph to attach per target.

An :class:`AnalysisSpec` bundles two things:

* **factories** -- callables that build one analysis work node for a given
  ``(wnid, target)`` pair.  ``factories`` produce nodes hanging directly off the
  target (or off its :class:`~amberscope.worknodes.stateslice.ScopeStateSlice`);
  ``terminal_factories`` produce fan-in nodes wired *after* all of them, which
  is exactly the shape ``TrajectoryAnalysisFlow`` uses for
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
from typing import Callable, Literal, Optional, Union

from amberstudio.worknodes import BaseWorkNode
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
    "SpecFactory",
    "BoundFactory",
    "requires",
    "factory_requirements",
    "missing_capabilities",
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


def _block_kwargs(spec: "AnalysisSpec") -> dict[str, object]:
    """Shared block-averaging keyword arguments."""
    return {
        "block_average": spec.block_average,
        "n_blocks": spec.block_n_blocks,
        "block_size": spec.block_size,
        "confidence_level": spec.block_confidence_level,
    }


# --------------------------------------------------------------------- amberstudio


@requires("ligand")
def _ligand_rmsd(spec: "AnalysisSpec", wnid: str, target: TargetNode) -> BaseWorkNode:
    del target
    return LigandRMSD(
        wnid,
        ligand_selection=spec.ligand_selection,
        fit_selection=None,
        reference_frame=0,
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


@requires("protein", "ligand")
def _binding_site_rmsd(spec: "AnalysisSpec", wnid: str, target: TargetNode) -> BaseWorkNode:
    del target
    return BindingSiteRMSD(
        wnid,
        selection=spec.binding_site_selection,
        fit_selection=spec.protein_rmsd_mask,
        reference_frame=0,
        logger=spec.logger,
        **_block_kwargs(spec),
    )


@requires("protein", "ligand")
def _binding_site_rmsf(spec: "AnalysisSpec", wnid: str, target: TargetNode) -> BaseWorkNode:
    del target
    return BindingSiteRMSF(
        wnid,
        mask=spec.binding_site_selection,
        fit_selection=spec.protein_rmsd_mask,
        by_residue=True,
        logger=spec.logger,
        **_block_kwargs(spec),
    )


@requires("protein", "ligand")
def _hbonds(spec: "AnalysisSpec", wnid: str, target: TargetNode) -> BaseWorkNode:
    del target
    return ProteinLigandHBondAnalysis(
        wnid,
        protein_selection=spec.protein_selection,
        ligand_selection=spec.ligand_selection,
        start=None,
        stop=None,
        step=1,
        d_a_cutoff=3.5,
        d_h_a_angle_cutoff=150.0,
        logger=spec.logger,
        **_block_kwargs(spec),
    )


# --------------------------------------------------------------------- amberscope
# Imported lazily inside the factories: `prolif` / `plotly` are required
# dependencies, but keeping the import at factory scope means a force-install
# missing them still leaves `AnalysisSpec` usable for specs that never build
# those nodes.


@requires("protein", "ligand")
def _contacts(spec: "AnalysisSpec", wnid: str, target: TargetNode) -> BaseWorkNode:
    del target
    from amberscope.worknodes.analysis.prolifcontacts import ProteinLigandContacts

    return ProteinLigandContacts(
        wnid,
        ligand_selection=spec.ligand_selection,
        protein_selection=spec.protein_selection,
        interactions=None,
        start=None,
        stop=None,
        step=spec.contacts_step,
        min_cores=spec.contacts_min_cores,
        parallel_strategy=spec.contacts_parallel_strategy,
        write_lignetwork_html=True,
        lignetwork_kind="aggregate",
        lignetwork_threshold=0.30,
        logger=spec.logger,
    )


@requires("protein", "ligand")
def _salt_bridges(spec: "AnalysisSpec", wnid: str, target: TargetNode) -> BaseWorkNode:
    del target
    from amberscope.worknodes.analysis.bridges import ProteinLigandSaltBridgeAnalysis

    return ProteinLigandSaltBridgeAnalysis(
        wnid,
        ligand_positive_selection=f"{spec.ligand_selection} and name N*",
        ligand_negative_selection=f"{spec.ligand_selection} and (name O* or name S*)",
        start=None,
        stop=None,
        step=spec.contacts_step,
        logger=spec.logger,
    )


@requires("protein", "ligand", "water")
def _water_bridges(spec: "AnalysisSpec", wnid: str, target: TargetNode) -> BaseWorkNode:
    del target
    from amberscope.worknodes.analysis.bridges import ProteinLigandWaterBridgeAnalysis

    return ProteinLigandWaterBridgeAnalysis(
        wnid,
        ligand_selection=spec.ligand_selection,
        protein_selection=spec.protein_selection,
        water_selection=spec.water_selection,
        ligand_distance_cutoff=3.5,
        protein_distance_cutoff=3.5,
        start=None,
        stop=None,
        step=spec.contacts_step,
        logger=spec.logger,
    )


@requires("ligand")
def _dihedrals(spec: "AnalysisSpec", wnid: str, target: TargetNode) -> BaseWorkNode:
    del target
    from amberscope.worknodes.analysis.dihedrals import LigandRotatableBondDihedrals

    return LigandRotatableBondDihedrals(
        wnid,
        ligand_selection=spec.ligand_selection,
        start=None,
        stop=None,
        step=1,
        logger=spec.logger,
    )


@requires("protein", "ligand")
def _report(spec: "AnalysisSpec", wnid: str, target: TargetNode) -> BaseWorkNode:
    del target
    from amberscope.worknodes.analysis.report import AnalysisHTMLReport

    return AnalysisHTMLReport(
        wnid,
        max_table_rows=50,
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
    terminal_factories : tuple[SpecFactory, ...]
        Node factories wired *after* every node from ``factories``.
    ligand_selection, protein_selection, binding_site_selection : str
        MDAnalysis selection strings shared by every factory.
    protein_rmsd_mask : str
        Selection used both as the protein RMSD mask and as the fit selection.
    water_selection : str
        Water selection used by the water-bridge analysis.
    block_average, block_n_blocks, block_size, block_confidence_level
        Block-averaging configuration forwarded to every block-aware node.
    contacts_step, contacts_min_cores, contacts_parallel_strategy, contacts_min_occupancy
        ProLIF contact-analysis knobs.
    torsion_bin_width_deg : float
        Dihedral histogram bin width used by the HTML report.
    logger : str or bool
        Logger selector forwarded to every node.

    Examples
    --------
    >>> spec = AnalysisSpec.rmsd() | AnalysisSpec.hbonds()
    >>> len(spec.factories)
    4
    >>> AnalysisSpec.rmsd(ligand_selection="resname UNL").ligand_selection
    'resname UNL'
    """

    factories: tuple[SpecFactory, ...] = field(default=())
    terminal_factories: tuple[SpecFactory, ...] = field(default=())

    ligand_selection: str = "resname LIG"
    protein_selection: str = "protein"
    binding_site_selection: str = "protein and around 5 resname LIG"
    protein_rmsd_mask: str = "protein and backbone"
    water_selection: str = "resname WAT HOH H2O TIP3 TIP4 TIP5 SOL"

    block_average: bool = False
    block_n_blocks: Optional[int] = None
    block_size: Optional[int] = None
    block_confidence_level: float = 0.95

    contacts_step: int = 100
    contacts_min_cores: int = 4
    contacts_parallel_strategy: Literal["chunk", "queue"] = "queue"
    contacts_min_occupancy: float = 0.10

    torsion_bin_width_deg: float = 20.0
    logger: Union[str, bool] = "file"

    def __post_init__(self) -> None:
        if not 0.0 < self.block_confidence_level < 1.0:
            raise ValueError(f"block_confidence_level must be within (0, 1). Got: {self.block_confidence_level}")
        if self.contacts_step < 1:
            raise ValueError(f"contacts_step must be >= 1. Got: {self.contacts_step}")
        if not 0.0 <= self.contacts_min_occupancy <= 1.0:
            raise ValueError(f"contacts_min_occupancy must be within [0, 1]. Got: {self.contacts_min_occupancy}")

    # ------------------------------------------------------------- composition

    def __or__(self, other: "AnalysisSpec") -> "AnalysisSpec":
        """Merge two specs; ``self``'s shared parameters win on conflict."""
        if not isinstance(other, AnalysisSpec):
            raise TypeError(f"Cannot combine AnalysisSpec with {type(other).__name__}.")
        merged_factories = self.factories + tuple(f for f in other.factories if f not in self.factories)
        merged_terminals = self.terminal_factories + tuple(
            f for f in other.terminal_factories if f not in self.terminal_factories
        )
        return replace(self, factories=merged_factories, terminal_factories=merged_terminals)

    def __len__(self) -> int:
        """Number of nodes one chain of this spec creates."""
        return len(self.factories) + len(self.terminal_factories)

    def bound_factories(self) -> tuple[BoundFactory, ...]:
        """Return ``factories`` as ``Callable[[str, TargetNode], BaseWorkNode]``."""
        return tuple(partial(factory, self) for factory in self.factories)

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
        (1, 4)
        >>> len(AnalysisSpec.default().factories_for("complex")[0])
        5
        """
        return _split_by_env(self.factories, env)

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
        """Ligand, protein, and binding-site RMSD (3 nodes)."""
        return cls(factories=(_ligand_rmsd, _protein_rmsd, _binding_site_rmsd), **kwargs)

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
        """ProLIF protein-ligand contacts (1 node). Requires the ``prolif`` extra."""
        return cls(factories=(_contacts,), **kwargs)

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

        ``AnalysisHTMLReport`` declares every analysis artifact as a *required*
        input, so this preset is only usable combined with a spec that produces
        all of them.  It is deliberately excluded from :meth:`default`.
        """
        return cls(terminal_factories=(_report,), **kwargs)

    @classmethod
    def default(cls, **kwargs) -> "AnalysisSpec":
        """The lean default: RMSD (3) + contacts (1) + hydrogen bonds (1).

        Kept small on purpose.  ``FlowABFEProduction`` with the shipped defaults
        has 4 complex + 2 binder production trials.  With
        ``states=("first", "last")`` and ``inject_analysis``'s default
        ``enforce_env=True``, the complex leg keeps all 5 factories and the
        ligand-only binder leg keeps only ``_ligand_rmsd``, so this is
        ``4 x 2 x (1 slice + 5 analysis) + 2 x 2 x (1 slice + 1 analysis) = 56``
        new nodes.
        """
        return cls(
            factories=(_ligand_rmsd, _protein_rmsd, _binding_site_rmsd, _contacts, _hbonds),
            **kwargs,
        )
