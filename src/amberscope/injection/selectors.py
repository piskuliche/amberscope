"""Selectors that find analysis targets inside an existing amberstudio DAG.

A *selector* is any ``Callable[[nx.DiGraph], list[TargetNode]]``.
:func:`inject_analysis` calls one to decide where to attach analysis subgraphs,
so users can supply their own without touching the injector.

Trial identity is read off the live work node instance first
(``node.trial`` / ``node.stage`` / ``node.reverse``, which
``LambdaMDRun.__init__`` stores and
``BaseLambdaMDWorkNode.fill_output_artifacts`` preserves onto
``BaseMdoutStates``).  The ``t{n}_{env}_{flow}`` work-node-id regex authored by
``FlowABFEProduction._add_trial`` is only a fallback for attributes that are
absent -- notably ``env``, which no work node carries as an attribute.
"""

from __future__ import annotations

import fnmatch
import logging
import re
from dataclasses import dataclass
from types import MappingProxyType
from typing import Iterable, Literal, Mapping, Optional, Sequence

import networkx as nx

from amberstudio.worknodes import BaseWorkNode
from amberstudio.worknodes.md import MDRun
from amberstudio.worknodes.mdalchemical import BaseLambdaMDWorkNode, LambdaMDRun

logger = logging.getLogger(__name__)

__all__ = (
    "TargetNode",
    "TRIAL_WNID_RE",
    "KNOWN_ENVIRONMENTS",
    "ENV_CAPABILITIES",
    "parse_trial_wnid",
    "select_md_nodes",
    "select_lambda_nodes",
    "production_trials",
    "exchange_trials",
)

#: Environments emitted by ``FlowABFEProduction`` / ``FlowRBFEOptProduction``.
KNOWN_ENVIRONMENTS: tuple[str, ...] = ("complex", "binder", "target")

#: What each production environment physically contains.
#:
#: An environment absent from this mapping -- and a ``TargetNode`` whose ``env``
#: could not be determined -- means *no gating*: every factory is considered
#: compatible.  This keeps ``select_md_nodes`` targets, hand-wired graphs, and
#: future environments working exactly as they do today.
#:
#: Read-only, like the ``KNOWN_ENVIRONMENTS`` tuple beside it: this is public API, and a
#: monkeypatch here would silently change gating for the whole process.
ENV_CAPABILITIES: Mapping[str, frozenset[str]] = MappingProxyType(
    {
        "complex": frozenset({"protein", "ligand", "water"}),
        "binder": frozenset({"ligand", "water"}),
        "target": frozenset({"protein", "water"}),
    }
)

#: The production-trial work-node-id convention, ``t{trial}_{env}_{flow}``.
TRIAL_WNID_RE = re.compile(rf"^t(?P<trial>\d+)_(?P<env>{'|'.join(KNOWN_ENVIRONMENTS)})_(?P<flow>.+)$")


@dataclass(frozen=True)
class TargetNode:
    """One MD or alchemical node an analysis subgraph can be attached to.

    Attributes
    ----------
    node : BaseWorkNode
        The live work node instance inside the DAG.
    kind : {"md", "lambda"}
        ``"md"`` nodes already emit ``BaseTrajectoryFile`` and need no adapter;
        ``"lambda"`` nodes emit lambda-keyed collections and require a
        :class:`~amberscope.worknodes.stateslice.ScopeStateSlice` in between.
    env : str or None
        ``"complex"``, ``"binder"`` or ``"target"`` when it could be determined.
    trial : int or None
        Trial index when it could be determined.
    stage : str or None
        Alchemical stage label when the node carries one.
    reverse : bool
        Whether the node runs the reversed schedule.
    """

    node: BaseWorkNode
    kind: Literal["md", "lambda"]
    env: Optional[str] = None
    trial: Optional[int] = None
    stage: Optional[str] = None
    reverse: bool = False

    @property
    def id(self) -> str:
        """Work node id of the wrapped node."""
        return self.node.id

    def key(self) -> dict[str, object]:
        """Return the provenance mapping stamped onto collector rows."""
        return {"env": self.env, "trial": self.trial, "stage": self.stage, "reverse": self.reverse}

    def tag(self) -> str:
        """Return a compact, filename-safe label for this target."""
        parts = [f"t{self.trial}" if self.trial is not None else "", self.env or "", self.stage or ""]
        joined = "_".join(part for part in parts if part)
        return joined or self.node.id


def parse_trial_wnid(node_id: str) -> tuple[Optional[int], Optional[str], Optional[str]]:
    """Parse a ``t{trial}_{env}_{flow}`` work node id.

    Parameters
    ----------
    node_id : str
        Work node identifier.

    Returns
    -------
    tuple[int or None, str or None, str or None]
        ``(trial, env, flow)``; all ``None`` when the id does not match.

    Examples
    --------
    >>> parse_trial_wnid("t3_complex_abfe")
    (3, 'complex', 'abfe')
    >>> parse_trial_wnid("equil2complex1_abfe")
    (None, None, None)
    """
    match = TRIAL_WNID_RE.match(node_id)
    if match is None:
        return None, None, None
    return int(match.group("trial")), match.group("env"), match.group("flow")


def _matches(node_id: str, include: Optional[Sequence[str]], exclude: Optional[Sequence[str]]) -> bool:
    """Apply glob ``include``/``exclude`` patterns against a work node id."""
    if include is not None and not any(fnmatch.fnmatch(node_id, pattern) for pattern in include):
        return False
    if exclude is not None and any(fnmatch.fnmatch(node_id, pattern) for pattern in exclude):
        return False
    return True


def _describe(node: BaseWorkNode, kind: Literal["md", "lambda"]) -> TargetNode:
    """Build a :class:`TargetNode`, preferring instance attributes over the id regex."""
    parsed_trial, parsed_env, _flow = parse_trial_wnid(node.id)
    trial = getattr(node, "trial", None)
    if trial is None:
        trial = parsed_trial
    env = getattr(node, "env", None) or parsed_env
    stage = getattr(node, "stage", None)
    reverse = bool(getattr(node, "reverse", False))
    return TargetNode(node=node, kind=kind, env=env, trial=trial, stage=stage, reverse=reverse)


def _dag_nodes(dag: nx.DiGraph) -> Iterable[BaseWorkNode]:
    """Iterate DAG nodes in a deterministic, id-sorted order."""
    return sorted((n for n in dag.nodes if isinstance(n, BaseWorkNode)), key=lambda n: n.id)


def select_md_nodes(
    dag: nx.DiGraph,
    *,
    include: Optional[Sequence[str]] = None,
    exclude: Optional[Sequence[str]] = None,
) -> list[TargetNode]:
    """Select every plain :class:`~amberstudio.worknodes.md.MDRun` in ``dag``.

    Parameters
    ----------
    dag : nx.DiGraph
        Flow or pipeline graph whose nodes are ``BaseWorkNode`` instances.
    include, exclude : Sequence[str], optional
        Glob patterns matched against ``node.id``.

    Returns
    -------
    list[TargetNode]
        Targets with ``kind == "md"``, sorted by node id.
    """
    return [
        _describe(node, "md")
        for node in _dag_nodes(dag)
        if _matches(node.id, include, exclude) and isinstance(node, MDRun)
    ]


def select_lambda_nodes(
    dag: nx.DiGraph,
    *,
    base: type = LambdaMDRun,
    include: Optional[Sequence[str]] = None,
    exclude: Optional[Sequence[str]] = None,
) -> list[TargetNode]:
    """Select alchemical MD nodes in ``dag``.

    Parameters
    ----------
    dag : nx.DiGraph
        Flow or pipeline graph.
    base : type, default ``LambdaMDRun``
        Class used for the ``isinstance`` test.  Pass
        ``BaseLambdaMDWorkNode`` to also catch ``LambdaAnhilation`` and
        ``LambdaAnhilationShift``.
    include, exclude : Sequence[str], optional
        Glob patterns matched against ``node.id``.

    Returns
    -------
    list[TargetNode]
        Targets with ``kind == "lambda"``, sorted by node id.

    Raises
    ------
    TypeError
        If ``base`` is not a ``BaseLambdaMDWorkNode`` subclass.
    """
    if not (isinstance(base, type) and issubclass(base, BaseLambdaMDWorkNode)):
        raise TypeError(f"`base` must be a BaseLambdaMDWorkNode subclass. Got: {base!r}")
    return [
        _describe(node, "lambda")
        for node in _dag_nodes(dag)
        if _matches(node.id, include, exclude) and isinstance(node, base)
    ]


def exchange_trials(
    dag: nx.DiGraph,
    *,
    env: Optional[str] = None,
    stage: Optional[str] = None,
) -> list[TargetNode]:
    """Select production trials that ran with Hamiltonian exchange on.

    :func:`production_trials` narrowed to the targets that actually emit a ``Remlog``.
    ``LambdaMDRun`` writes one only when ``exchange=True``
    (``mdalchemical.py`` builds the path as ``... if self.exchange else None``), so a
    replica-exchange spec pointed at a non-exchange trial would create nodes whose only
    input never arrives.

    The flag is read off the **live work node instance**, consistent with how
    ``_describe`` already reads ``trial`` / ``env`` / ``stage`` / ``reverse``.  There is no
    wnid convention encoding it, so there is no fallback: a node that does not expose
    ``exchange`` is treated as not exchanging.

    This is a *selector*, not a capability.  ``ENV_CAPABILITIES`` is a vocabulary of
    physical components -- protein, ligand, water -- and "the run wrote a remlog" is not
    one of those; expressing it there would also mean editing a mapping whose contents are
    hard-asserted by the test suite.

    Parameters
    ----------
    dag : nx.DiGraph
        The flow or pipeline graph.
    env : str, optional
        Keep only this environment.
    stage : str, optional
        Keep only this stage.

    Returns
    -------
    list of TargetNode
    """
    candidates = production_trials(dag, env=env, stage=stage)
    selected = [target for target in candidates if bool(getattr(target.node, "exchange", False))]
    if candidates and not selected:
        # Distinguish "this run genuinely had no exchange" from "the attribute moved and
        # this selector now matches nothing". Both produce an empty injection, and without
        # a log the second is indistinguishable from success.
        logger.info(
            "exchange_trials selected 0 of %d production trials: none reports exchange=True. "
            "If this run used H-REMD, check that LambdaMDRun still exposes an `exchange` attribute.",
            len(candidates),
        )
    return selected


def production_trials(
    dag: nx.DiGraph,
    *,
    env: Optional[str] = None,
    stage: Optional[str] = None,
) -> list[TargetNode]:
    """Select the production ``LambdaMDRun`` of every trial -- the common case.

    Production nodes are the only alchemical nodes named ``t{trial}_{env}_{flow}``
    (heat/equil nodes use ``heat{env}{trial}_{flow}``), so the id pattern is what
    separates production from equilibration.  ``trial``/``stage``/``reverse`` are
    still read off the instance.

    Parameters
    ----------
    dag : nx.DiGraph
        Flow or pipeline graph.
    env : str, optional
        Keep only this environment (``"complex"``, ``"binder"``, ``"target"``).
    stage : str, optional
        Keep only nodes whose ``stage`` attribute equals this value.

    Returns
    -------
    list[TargetNode]
        Production targets, sorted by node id.

    Examples
    --------
    >>> from amberstudio.flows import FlowABFEProduction  # doctest: +SKIP
    >>> flow = FlowABFEProduction(name="abfe", end_trial_complex=4, end_trial_binder=2)  # doctest: +SKIP
    >>> [(t.env, t.trial) for t in production_trials(flow.dag)]  # doctest: +SKIP
    [('binder', 1), ('binder', 2), ('complex', 1), ..., ('complex', 4)]
    """
    targets = [
        target
        for target in select_lambda_nodes(dag, base=LambdaMDRun)
        if TRIAL_WNID_RE.match(target.node.id) is not None
    ]
    if env is not None:
        targets = [target for target in targets if target.env == env]
    if stage is not None:
        targets = [target for target in targets if target.stage == stage]
    return targets
