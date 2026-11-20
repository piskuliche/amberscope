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
from typing import TYPE_CHECKING, Iterable, Literal, Mapping, Optional, Sequence

import networkx as nx

from amberstudio.worknodes import BaseWorkNode
from amberstudio.worknodes.md import MDRun
from amberstudio.worknodes.mdalchemical import BaseLambdaMDWorkNode, LambdaMDRun

from amberscope.injection.legs import KNOWN_LEGS, env_for_leg

if TYPE_CHECKING:  # pragma: no cover - annotation only; `spec` imports this module
    from amberscope.injection.spec import LigandTarget

logger = logging.getLogger(__name__)

__all__ = (
    "TargetNode",
    "TRIAL_WNID_RE",
    "KNOWN_ENVIRONMENTS",
    "ENV_CAPABILITIES",
    "parse_trial_leg",
    "parse_trial_wnid",
    "select_md_nodes",
    "select_lambda_nodes",
    "production_trials",
    "exchange_trials",
)

#: Environments emitted by the production flows: ``complex``/``binder``/``target``
#: (ABFE, RBFE, CBFE) and ``vacuum`` (the gas-phase leg of ASFE / RSFE).
KNOWN_ENVIRONMENTS: tuple[str, ...] = ("complex", "binder", "target", "vacuum")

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
        # The ligand alone, in the gas phase.
        "vacuum": frozenset({"ligand"}),
    }
)

#: The production-trial work-node-id convention, ``t{trial}_{leg}_{flow}``.
#:
#: Matches the **leg**, not the environment.  ``FlowCBFEProduction`` names its
#: production trials ``f"t{trial_num}_{node_system_label}_{name}"`` with
#: ``node_system_label`` in ``complex`` / ``binder_src`` / ``binder_dst``
#: (``amberstudio/src/amberstudio/flows/cbfeproduction.py:334,384,432,791``), and
#: the leg is stored **nowhere else** -- no work node carries it as an attribute.
#: Two legs, one environment: :func:`~amberscope.injection.legs.env_for_leg`
#: collapses both binder legs to ``binder`` for gating, while the leg itself is what
#: says which *ligand* is physically present.
#:
#: :data:`~amberscope.injection.legs.KNOWN_LEGS` is ordered longest-first because
#: Python's ``|`` is first-match: with ``binder`` ahead of ``binder_src`` this would
#: match the prefix of ``t1_binder_src_cbfeproduction`` and hand back leg
#: ``"binder"`` plus the corrupted flow name ``"src_cbfeproduction"``.
#:
#: Checked against amberstudio dev (b980d407): the production trials of ABFE, RBFE and
#: CBFE (both schedules), ASFE/RSFE (``t{n}_binder_*`` and, under ``vacuum_leg="md"``/
#: ``"both"``, ``t{n}_vacuum_*``) all match; the ``opt_*``/``optshift*`` schedule
#: burn-ins, ``vacuumreweight_t{n}_*`` / ``complexreweight_t{n}_*`` replays and the
#: co-ion ``chg{n}_*`` charge stage do not.
TRIAL_WNID_RE = re.compile(rf"^t(?P<trial>\d+)_(?P<leg>{'|'.join(KNOWN_LEGS)})_(?P<flow>.+)$")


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
        ``"complex"``, ``"binder"``, ``"target"`` or ``"vacuum"`` when it could be
        determined.
        What the target physically *contains*, and therefore what gates the
        factories.  Both CBFE binder legs collapse to ``"binder"``.
    trial : int or None
        Trial index when it could be determined.
    stage : str or None
        Alchemical stage label when the node carries one.
    reverse : bool
        Whether the node runs the reversed schedule.
    leg : str or None
        The **full** leg -- ``binder_src`` stays distinct from ``binder_dst``, which
        :attr:`env` cannot express.  Two legs share one environment because they gate
        the same, but they hold *different* ligands, so this is what
        :func:`~amberscope.injection.legs.ligands_for_leg` scopes on.
    ligands : tuple[LigandTarget, ...]
        This target's own ligand list, overriding the call-wide one
        ``inject_analysis`` was given.  Empty (the default) means "use the call-wide
        list", which is every pre-CBFE caller and keeps their graphs identical.
        :func:`~amberscope.injection.inject.inject_cbfe_analysis` is what fills it.
    """

    node: BaseWorkNode
    kind: Literal["md", "lambda"]
    env: Optional[str] = None
    trial: Optional[int] = None
    stage: Optional[str] = None
    reverse: bool = False
    leg: Optional[str] = None
    ligands: tuple[LigandTarget, ...] = ()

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
    return int(match.group("trial")), env_for_leg(match.group("leg")), match.group("flow")


def parse_trial_leg(node_id: str) -> Optional[str]:
    """Return the **leg** a ``t{trial}_{leg}_{flow}`` work node id names.

    The leg-preserving companion to :func:`parse_trial_wnid`, which collapses
    ``binder_src``/``binder_dst`` to the ``binder`` *environment* they gate as.  Kept
    separate rather than added as a fourth element of that tuple, because the tuple
    is public API and callers unpack it positionally.

    Parameters
    ----------
    node_id : str

    Returns
    -------
    str or None
        ``None`` when the id does not match the convention.

    Examples
    --------
    >>> parse_trial_leg("t1_binder_src_cbfeproduction")
    'binder_src'
    >>> parse_trial_leg("t3_complex_abfe")
    'complex'
    >>> parse_trial_leg("equil2complex1_abfe") is None
    True
    """
    match = TRIAL_WNID_RE.match(node_id)
    return None if match is None else match.group("leg")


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
    # No amberstudio work node stores its leg -- `node_system_label` reaches only the
    # wnid f-string -- so the id is the sole source, and an instance attribute is
    # honoured first purely so a caller can override it.
    leg = getattr(node, "leg", None) or parse_trial_leg(node.id)
    stage = getattr(node, "stage", None)
    reverse = bool(getattr(node, "reverse", False))
    return TargetNode(node=node, kind=kind, env=env, trial=trial, stage=stage, reverse=reverse, leg=leg)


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

    A ``LambdaMDRun`` built with ``reweight=True`` is a ``pmemd --reweight`` replay of
    another trial's frames (ASFE/RSFE ``vacuum_leg="reweight"``/``"both"``,
    ``FlowDerivedSolvation``), not sampling: it writes no trajectory of its own, so it
    is never a production target, whatever its id.

    Parameters
    ----------
    dag : nx.DiGraph
        Flow or pipeline graph.
    env : str, optional
        Keep only this environment (``"complex"``, ``"binder"``, ``"target"``,
        ``"vacuum"``).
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
        if TRIAL_WNID_RE.match(target.node.id) is not None and not getattr(target.node, "reweight", False)
    ]
    if env is not None:
        targets = [target for target in targets if target.env == env]
    if stage is not None:
        targets = [target for target in targets if target.stage == stage]
    return targets
