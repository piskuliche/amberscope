"""Reusable single-trajectory analysis flow, plus the ``with_analysis`` helper.

``ScopeMDAnalysisFlow`` is the ``TrajectoryAnalysisFlow`` shape from
``ideayacustom`` minus the S3/tar runners: a plain ``BaseFlow`` whose root feeds
one analysis node per :class:`~amberscope.injection.spec.AnalysisSpec` factory,
and whose terminal factories fan in before ``leaf``.  It is useful both
standalone (append it to a pipeline that already has topology + trajectory
artifacts) and as documentation of the subgraph shape
:func:`~amberscope.injection.inject.inject_analysis` builds per target.

``printflow --module amberscope.flows`` lists the flows defined here.
"""

from __future__ import annotations

import logging
from typing import Any, Optional

from amberstudio.flows import BaseFlow
from amberstudio.worknodes import BaseWorkNode

from amberscope.injection.inject import inject_analysis, inject_cbfe_analysis
from amberscope.injection.selectors import TargetNode
from amberscope.injection.spec import AnalysisSpec

from amberscope.worknodes.s3analysis import build_s3_analysis_node

__all__ = ("ScopeMDAnalysisFlow", "with_analysis", "with_cbfe_analysis")

logger = logging.getLogger(__name__)


class ScopeMDAnalysisFlow(BaseFlow):
    """Single-trajectory analysis subgraph built from an :class:`AnalysisSpec`.

    Parameters
    ----------
    name : str, default ``"scope_mdanalysis"``
        Flow name; every created work node id ends with ``_{name}``.
    spec : AnalysisSpec, optional
        Which analysis nodes to create.  Defaults to ``AnalysisSpec.default()``.
    env : str, optional
        Environment label recorded on the synthetic :class:`TargetNode` handed
        to the factories.  When it names a known environment it **also gates**
        the spec: factories the environment cannot satisfy are never built, so
        this flow and :func:`~amberscope.injection.inject.inject_analysis` agree.
        ``None`` -- the default -- builds every factory.
    trial : int, optional
        Trial index recorded on the synthetic :class:`TargetNode`.
    s3_analysis_url : str, optional
        When given, a single
        :class:`~amberscope.worknodes.s3analysis.ScopeS3AnalysisBackup` funnel is
        appended as a **side branch** (not on the ``leaf`` path) and every analysis
        and terminal node fans into it.  Trajectories are never uploaded.
    s3_mover : Any, optional
        Pre-built S3 mover injected into the backup node, for tests.  Ignored when
        ``s3_analysis_url`` is ``None``.

    Attributes
    ----------
    analysis_nodes : list[BaseWorkNode]
        Nodes hanging directly off ``root``.
    terminal_nodes : list[BaseWorkNode]
        Fan-in nodes wired between ``analysis_nodes`` and ``leaf``.
    s3_analysis_node : ScopeS3AnalysisBackup or None
        The side-branch uploader, when ``s3_analysis_url`` was given.

    Raises
    ------
    ImportError
        If ``s3_analysis_url`` is given but boto3 / ``S3Backup`` is unavailable.

    Examples
    --------
    >>> flow = ScopeMDAnalysisFlow("demo", spec=AnalysisSpec.rmsd())
    >>> sorted(n.id for n in flow.analysis_nodes)
    ['binding_site_rmsd_demo', 'ligand_rmsd_demo', 'protein_rmsd_demo']
    """

    def __init__(
        self,
        name: str = "scope_mdanalysis",
        *,
        spec: Optional[AnalysisSpec] = None,
        env: Optional[str] = None,
        trial: Optional[int] = None,
        s3_analysis_url: Optional[str] = None,
        s3_mover: Optional[Any] = None,
    ) -> None:
        super().__init__(name)
        self.spec = AnalysisSpec.default() if spec is None else spec

        # The factories accept a TargetNode so they can specialize per trial.
        # Standalone, the flow's own root stands in for the MD producer.
        target = TargetNode(node=self.root, kind="md", env=env, trial=trial)

        # Same gating rule as `inject_analysis`: a known `env` drops the factories it
        # cannot satisfy, an unknown or absent one keeps everything.
        factories, gated = self.spec.factories_for(env)
        terminal_factories, gated_terminals = self.spec.terminal_factories_for(env)
        # Gating is never silent: `inject_analysis` records it on `InjectionResult.skipped`,
        # and a standalone flow has nowhere to record it, so it says so in the log instead.
        for factory, missing in (*gated, *gated_terminals):
            logger.info(
                "%s: skipping %s in env '%s'; it needs %s, which this environment lacks.",
                self.name,
                _factory_name(factory),
                env,
                ", ".join(sorted(missing)),
            )

        self.analysis_nodes: list[BaseWorkNode] = []
        for factory in factories:
            node = factory(self.spec, f"{_factory_name(factory)}_{self.name}", target)
            self.dag.add_edge(self.root, node)
            self.analysis_nodes.append(node)

        # A terminal is a fan-in node: with nothing to fan in it would enter the graph
        # parentless, so a fully gated spec builds no terminals either.
        self.terminal_nodes: list[BaseWorkNode] = []
        for factory in terminal_factories if self.analysis_nodes else ():
            terminal = factory(self.spec, f"{_factory_name(factory)}_{self.name}", target)
            for node in self.analysis_nodes:
                self.dag.add_edge(node, terminal)
            self.dag.add_edge(terminal, self.leaf)
            self.terminal_nodes.append(terminal)

        if not self.terminal_nodes:
            for node in self.analysis_nodes:
                self.dag.add_edge(node, self.leaf)

        # Side branch: the uploader is never on the ``leaf`` path, so it cannot
        # gate the analysis outputs a downstream flow consumes.
        self.s3_analysis_node = build_s3_analysis_node(
            s3_analysis_url,
            wnid=f"s3analysis_{self.name}",
            flow_name=self.name,
            s3_mover=s3_mover,
        )
        if self.s3_analysis_node is not None:
            for node in [*self.analysis_nodes, *self.terminal_nodes]:
                self.dag.add_edge(node, self.s3_analysis_node)


def _factory_name(factory: Any) -> str:
    """Derive a stable work node id component from a factory callable."""
    name = getattr(factory, "__name__", None)
    if name is None:
        name = getattr(getattr(factory, "func", None), "__name__", "node")
    return str(name).lstrip("_")


def with_analysis(
    flow: BaseFlow,
    spec: Optional[AnalysisSpec] = None,
    **kwargs: Any,
) -> BaseFlow:
    """Inject analysis into ``flow`` in place and return it, for fluent composition.

    Parameters
    ----------
    flow : BaseFlow
        Flow to mutate.
    spec : AnalysisSpec, optional
        Passed to :func:`~amberscope.injection.inject.inject_analysis`.
        Defaults to ``AnalysisSpec.default()``.
    **kwargs
        Passed through to :func:`~amberscope.injection.inject.inject_analysis`
        (``select``, ``states``, ``collect``, ``report``, ``wnid_prefix``,
        ``skippable``).

    Returns
    -------
    BaseFlow
        The same ``flow`` instance, now carrying the analysis subgraphs.
    """
    inject_analysis(flow, AnalysisSpec.default() if spec is None else spec, **kwargs)
    return flow


def with_cbfe_analysis(
    flow: BaseFlow,
    spec: Optional[AnalysisSpec] = None,
    **kwargs: Any,
) -> BaseFlow:
    """Inject leg-scoped CBFE analysis into ``flow`` in place, for fluent composition.

    The CBFE counterpart of :func:`with_analysis`.  Use it instead of
    ``with_analysis(flow, spec, ligands=dual_topology_ligands())``, which applies one
    flat ligand list to every leg and therefore builds ``resname L02`` analyses on a
    ``binder_src`` box, where they match zero atoms.

    Parameters
    ----------
    flow : BaseFlow
        Flow to mutate.  A ``FlowCBFEProduction``, or anything whose production trial
        ids follow ``t{trial}_{leg}_{flow}``.
    spec : AnalysisSpec, optional
        Passed to :func:`~amberscope.injection.inject.inject_cbfe_analysis`, which
        defaults it to ``AnalysisSpec.default() | AnalysisSpec.report()``.  One spec
        covers all three legs; the environment gating specialises it per leg.
    **kwargs
        Passed through to :func:`~amberscope.injection.inject.inject_cbfe_analysis`
        (``ligands``, ``select``, ``states``, ``collect``, ``report``,
        ``wnid_prefix``, ``skippable``, ``s3_analysis_url``).

    Returns
    -------
    BaseFlow
        The same ``flow`` instance, now carrying the analysis subgraphs.
    """
    inject_cbfe_analysis(flow, spec, **kwargs)
    return flow
