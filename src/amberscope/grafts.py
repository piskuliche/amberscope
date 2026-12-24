"""amberscope analysis as an amberstudio **graft**: facet-matched, attached before ``append_flow``.

Requires an amberstudio with :mod:`amberstudio.grafts` and the ``Duty.RESULTS_ARCHIVE`` facet (the
grafts line); importing this module elsewhere raises ``ImportError``, and
:func:`~amberscope.injection.inject_analysis` keeps working there unchanged.

Usage::

    flow = FlowABFEProduction("abfe", ..., results_h5=True)
    graft = GraftScopeAnalysis()                 # same knobs as inject_analysis
    flow.attach(graft)                           # before Pipeline.append_flow
    graft.result                                 # the InjectionResult

The graph is built by the same code as :func:`~amberscope.injection.inject_analysis`
(``inject._inject``), so both produce the same nodes. Three things differ:

**Selection is by facet.** A target is a node the flow labelled ``duty=PRODUCTION``, not a node
whose id matches ``TRIAL_WNID_RE``. Its environment, trial, stage and leg are still read the way
:func:`~amberscope.injection.selectors.select_lambda_nodes` reads them, so the node ids, the
environment gating and the CBFE leg scoping are identical. ``pmemd --reweight`` replays are skipped
as on main: they write no trajectory. The results archives are the ``duty=RESULTS_ARCHIVE`` nodes
that feed a downstream node.

**Nothing is edged into ``leaf``.** The graft sink policy lets a graft add edges into an existing
node only for an edgembar-XML correction or, from a node it creates, into a ``RESULTS_ARCHIVE``.
Terminals, the collector and the reporter therefore stay side branches (they still run), and the
only path from the analysis to ``leaf`` is payload -> archive -> leaf. A flow without
``results_h5=True`` keeps its analysis outputs in the work directories (and S3, if asked) only.

**The graft must be attached on every launch.** A graft changes ``flow.dag`` at build time; a
resumed pipeline rebuilds its flows from the script, so a script that attaches the graft gets the
same graph again, and one that stops attaching it loses the analysis nodes from the graph.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping, Sequence
from typing import Any, Optional, Union

import networkx as nx

from amberstudio.primitives import AttachmentError
from amberstudio.grafts import BaseGraft, Duty, FacetMatches, Facets, FacetWant, GraphDraft, Role
from amberstudio.worknodes import BaseWorkNode
from amberstudio.worknodes.mdalchemical import LambdaMDRun

from amberscope.injection.inject import (
    InjectionResult,
    _inject,
    cbfe_leg_scoped,
    dual_topology_ligands,
)
from amberscope.injection.selectors import TargetNode, select_lambda_nodes
from amberscope.injection.spec import AnalysisSpec, LigandTarget
from amberscope.worknodes.resultsh5payload import RESULTS_H5_DEFAULT_TIER

__all__ = ("GraftScopeAnalysis", "GraftScopeCBFEAnalysis", "facet_production_trials")

logger = logging.getLogger(__name__)


class _DraftWriter:
    """The injection writer over a ``GraphDraft``: records edges, never touches ``leaf``.

    ``dag`` is a shadow copy of the flow plus every recorded edge, because the injection body reads
    its own additions back; the draft is what gets committed.
    """

    def __init__(self, draft: GraphDraft) -> None:
        self._draft = draft
        self.dag: nx.DiGraph = nx.DiGraph(draft.base)

    def connect(self, parent: BaseWorkNode, child: BaseWorkNode) -> None:
        self._draft.add_edge(parent, child)
        self.dag.add_edge(parent, child)

    def link_to_leaf(self, node: BaseWorkNode) -> None:
        """No-op: the sink policy forbids edges into ``leaf``; the node stays a side branch."""
        del node

    def finalize(self) -> None:
        """Nothing to do: ``BaseFlow.attach`` commits the draft."""


def facet_production_trials(production: Sequence[BaseWorkNode]) -> Callable[[nx.DiGraph], list[TargetNode]]:
    """A selector over the given facet-matched production nodes.

    The targets are the facet-matched nodes that
    :func:`~amberscope.injection.selectors.select_lambda_nodes` also recognises (it supplies each
    target's environment, trial, stage and leg, exactly as on the injector path). Reweight replays
    (``reweight=True``) are dropped: they write no trajectory. A facet-matched node the selector does
    not recognise is logged at WARNING by id, and a selection left empty raises
    :class:`~amberstudio.primitives.AttachmentError`, so the graft never attaches nothing silently.
    """
    wanted = {node.id for node in production}
    replays = {node.id for node in production if getattr(node, "reweight", False)}

    def _select(dag: nx.DiGraph) -> list[TargetNode]:
        targets = [
            target
            for target in select_lambda_nodes(dag, base=LambdaMDRun)
            if target.node.id in wanted and target.node.id not in replays
        ]
        unrecognised = sorted(wanted - replays - {target.node.id for target in targets})
        if unrecognised:
            logger.warning(
                "%d production node(s) carry duty=PRODUCTION but are not LambdaMDRun trials the "
                "selector can parse; they get no analysis: %s",
                len(unrecognised),
                ", ".join(unrecognised),
            )
        if not targets:
            raise AttachmentError(
                f"None of the {len(wanted)} duty=PRODUCTION node(s) is an analysable trial "
                f"({len(replays)} reweight replay(s)); nothing to attach the analysis to."
            )
        return targets

    return _select


class GraftScopeAnalysis(BaseGraft):
    """Attach the amberscope analysis to every production trial of a faceted flow.

    Parameters mirror :func:`~amberscope.injection.inject_analysis` (``select`` excepted: the
    facets select). After :meth:`BaseFlow.attach <amberstudio.flows.BaseFlow.attach>` returns,
    :attr:`result` holds the :class:`~amberscope.injection.InjectionResult`.

    One instance attaches to one flow: :attr:`result` belongs to that flow, so attaching the same
    instance again raises. Build a new graft per flow (and per launch).

    ``ligands`` left at ``None`` is read from the production nodes' ``role`` facet: no role (ABFE,
    ASFE) keeps the spec's ligand selection (``resname LIG``); ``Role.BOTH`` on every node (an RBFE
    dual-topology edge) uses :func:`~amberscope.injection.dual_topology_ligands`, because the edge's
    ligands are ``L01``/``L02`` and ``resname LIG`` would match no atom. Pass ``ligands=()`` to keep
    the spec's selection on any flow.

    Raises
    ------
    AttachmentError
        From ``attach``, when the flow labels no node ``duty=PRODUCTION`` (an unfaceted flow), when
        none of those nodes is an analysable trial, when this instance was already applied, or when
        ``ligands`` is ``None`` and a production node carries ``Role.SRC``/``Role.DST`` (CBFE legs:
        use :class:`GraftScopeCBFEAnalysis`) or only some of the production nodes carry a
        role.
    """

    def __init__(
        self,
        spec: Optional[AnalysisSpec] = None,
        *,
        states: Sequence[Union[str, float]] = ("first", "last"),
        collect: bool = True,
        report: bool = True,
        wnid_prefix: str = "scope",
        skippable: bool = True,
        link_trajectory: str = "auto",
        enforce_env: bool = True,
        fails_system: bool = False,
        s3_analysis_url: Optional[str] = None,
        s3_mover: Optional[Any] = None,
        s3_analysis_kwargs: Optional[Mapping[str, Any]] = None,
        ligands: Optional[Sequence[LigandTarget]] = None,
        results_h5: str = RESULTS_H5_DEFAULT_TIER,
    ) -> None:
        self.spec = AnalysisSpec.default() if spec is None else spec
        self.options: dict[str, Any] = dict(
            states=states,
            collect=collect,
            report=report,
            wnid_prefix=wnid_prefix,
            skippable=skippable,
            link_trajectory=link_trajectory,
            enforce_env=enforce_env,
            fails_system=fails_system,
            s3_analysis_url=s3_analysis_url,
            s3_mover=s3_mover,
            s3_analysis_kwargs=s3_analysis_kwargs,
            ligands=ligands,
            results_h5=results_h5,
        )
        self.result: Optional[InjectionResult] = None

    def wants(self) -> tuple[FacetWant, ...]:
        return (
            FacetWant(name="production", match=Facets(duty=Duty.PRODUCTION), min_count=1),
            FacetWant(name="archive", match=Facets(duty=Duty.RESULTS_ARCHIVE), min_count=0),
        )

    def _selector(self, production: Sequence[BaseWorkNode]) -> Callable[[nx.DiGraph], list[TargetNode]]:
        return facet_production_trials(production)

    def apply(self, matches: FacetMatches, draft: GraphDraft) -> None:
        if self.result is not None:
            raise AttachmentError(
                f"This {type(self).__name__} was already applied to a flow; build a new one per flow."
            )
        # A `RESULTS_ARCHIVE` with no successor is not wired into the flow (nothing downstream reads
        # it), so a payload edged into it would never reach `leaf`; the injector path skips it too.
        archives = [node for node in matches["archive"] if draft.base.out_degree(node) > 0]
        options = dict(self.options)
        if options["ligands"] is None:
            options["ligands"] = _default_ligands(matches["production"])
        self.result = _inject(
            _DraftWriter(draft),
            self.spec,
            select=self._selector(matches["production"]),
            archives=archives,
            **options,
        )


def _default_ligands(production: Sequence[BaseWorkNode]) -> tuple[LigandTarget, ...]:
    """The ligands a relative flow's production holds, read from the ``role`` facet; ``()`` keeps the spec's."""
    roles = {getattr(node.facets, "role", None) for node in production}
    if roles == {None}:
        return ()
    if roles == {Role.BOTH}:
        logger.info("GraftScopeAnalysis: relative-edge production (role=both); ligands default to L01/L02.")
        return dual_topology_ligands()
    named = sorted("none" if r is None else str(r) for r in roles)
    if None in roles:
        raise AttachmentError(
            f"GraftScopeAnalysis: only some production nodes carry a role ({named}), so no one ligand selection "
            "fits them all. Pass ligands= explicitly."
        )
    raise AttachmentError(
        f"GraftScopeAnalysis: production nodes carry roles {named}, i.e. CBFE legs "
        "holding one ligand each. Use GraftScopeCBFEAnalysis, or pass ligands= explicitly."
    )


class GraftScopeCBFEAnalysis(GraftScopeAnalysis):
    """:class:`GraftScopeAnalysis` with each CBFE leg scoped to the ligands it holds.

    The graft counterpart of :func:`~amberscope.injection.inject_cbfe_analysis`: ``ligands``
    (default :func:`~amberscope.injection.dual_topology_ligands`) is positional, entry 0 for
    ``binder_src`` and entry 1 for ``binder_dst``, both on ``complex``; the default spec adds the
    per-trial report, as there.
    """

    def __init__(
        self, spec: Optional[AnalysisSpec] = None, *, ligands: Optional[Sequence[LigandTarget]] = None, **kwargs: Any
    ) -> None:
        if spec is None:
            spec = AnalysisSpec.default() | AnalysisSpec.report()
        # Each leg is scoped by `cbfe_leg_scoped`; the shared selection stays the spec's.
        super().__init__(spec, ligands=(), **kwargs)
        self.leg_ligands: tuple[LigandTarget, ...] = dual_topology_ligands() if ligands is None else tuple(ligands)

    def _selector(self, production: Sequence[BaseWorkNode]) -> Callable[[nx.DiGraph], list[TargetNode]]:
        return cbfe_leg_scoped(facet_production_trials(production), self.leg_ligands)
