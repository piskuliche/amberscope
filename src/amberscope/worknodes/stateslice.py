"""Adapter worknode that slices one lambda window out of an alchemical run.

``LambdaMDRun`` (and every other ``BaseLambdaMDWorkNode``) emits *collection*
artifacts -- ``BaseTrajectoryStatesFile``, ``BaseRestartStatesFile``,
``BaseMdoutStates`` -- which are keyed by lambda value and live in a different
artifact hierarchy from ``BaseTrajectoryFile``.  Every trajectory-analysis
worknode in amberstudio/amberscope declares
``input_artifact_types=(BaseTopologyFile, BaseTrajectoryFile)``, so none of them
can consume alchemical output directly.

:class:`ScopeStateSlice` is the adapter that closes that gap.  It differs from
amberstudio's ``FilterStates`` in three ways that matter for injection:

1. **The window is resolved at run time.**  ``state`` accepts ``"first"``,
   ``"last"`` or an explicit lambda value.  The ``LambdaSchedule`` is produced
   upstream *at run time*, so a DAG injector cannot know the concrete lambda
   values when it wires the graph.
2. **Topology and structure reference are forwarded.**  The downstream analysis
   node therefore has the slice as its *only* predecessor, which avoids the
   ancestor-collision guard in
   ``amberstudio.schedulers.schedulers.BaseScheduler.get_output_from_ancestors``.
3. **Provenance is stamped.**  ``stage`` / ``trial`` / ``reverse`` are read off
   the input ``BaseMdoutStates`` (preserved there by
   ``BaseLambdaMDWorkNode.fill_output_artifacts``) and copied, together with the
   resolved lambda, onto every emitted artifact.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Optional, Union

from amberstudio.artifacts import (
    ArtifactContainer,
    BaseArtifact,
    BaseMdoutStates,
    BaseRestartStatesFile,
    BaseStatesFile,
    BaseStructureReferenceFile,
    BaseTopologyFile,
    BaseTrajectoryFile,
    BaseTrajectoryStatesFile,
)
from amberstudio.primitives import dirpath_t
from amberstudio.worknodes import BaseSingleWorkNode, worknodehelper

__all__ = ("ScopeStateSlice", "STATE_FIRST", "STATE_LAST", "lambda_tag")

STATE_FIRST = "first"
STATE_LAST = "last"

#: Attributes copied off the input ``BaseMdoutStates`` onto every emitted artifact.
_PROVENANCE_ATTRS = ("stage", "trial", "reverse")


def lambda_tag(state: Union[str, float, int]) -> str:
    """Return a filesystem/worknode-id safe tag for a requested lambda window.

    Parameters
    ----------
    state : str or float or int
        Either ``"first"``, ``"last"``, or a lambda value.

    Returns
    -------
    str
        ``"first"`` / ``"last"`` verbatim; numeric values become e.g.
        ``0.5 -> "l0p50000"`` so the tag is safe inside a work node id.

    Examples
    --------
    >>> lambda_tag("first")
    'first'
    >>> lambda_tag(0.5)
    'l0p50000'
    """
    if isinstance(state, str) and state.lower() in (STATE_FIRST, STATE_LAST):
        return state.lower()
    return f"l{float(state):.5f}".replace(".", "p").replace("-", "m")


@worknodehelper(
    file_exists=True,
    input_artifact_types=(BaseTopologyFile, BaseTrajectoryStatesFile),
    optional_artifact_types=(BaseStructureReferenceFile, BaseMdoutStates, BaseRestartStatesFile),
    output_artifact_types=(BaseTopologyFile, BaseTrajectoryFile, BaseStructureReferenceFile),
    need_all_input_artifacts=True,
)
class ScopeStateSlice(BaseSingleWorkNode):
    """Slice a single lambda window out of an alchemical states collection.

    Parameters
    ----------
    wnid : str
        Work node identifier.
    *args
        Positional arguments forwarded to :class:`BaseSingleWorkNode`.
    state : str or float, default ``"first"``
        Which lambda window to slice.  ``"first"`` and ``"last"`` are resolved
        against the *sorted* state keys of the incoming collection at run time;
        anything else is interpreted as an explicit lambda value.
    **kwargs
        Keyword arguments forwarded to :class:`BaseSingleWorkNode`.

    Raises
    ------
    ValueError
        If ``state`` is a string that is neither ``"first"``/``"last"`` nor
        convertible to ``float``.

    Examples
    --------
    >>> node = ScopeStateSlice("scope_slice_t1_complex_last", state="last")
    >>> node.state
    'last'
    """

    def __init__(
        self,
        wnid: str,
        *args,
        state: Union[str, float] = STATE_FIRST,
        **kwargs,
    ) -> None:
        super().__init__(wnid=wnid, *args, **kwargs)
        self.state = self._validate_state(state)

    @staticmethod
    def _validate_state(state: Union[str, float]) -> Union[str, float]:
        """Normalize and validate the requested window selector."""
        if isinstance(state, str):
            lowered = state.lower()
            if lowered in (STATE_FIRST, STATE_LAST):
                return lowered
            try:
                return float(state)
            except ValueError as exc:
                raise ValueError(
                    f"`state` must be '{STATE_FIRST}', '{STATE_LAST}', or a lambda value. Got: {state!r}"
                ) from exc
        if isinstance(state, (int, float)):
            return float(state)
        raise ValueError(f"`state` must be a str or float. Got: {type(state).__name__}")

    def resolve_state_key(self, states_art: BaseStatesFile) -> str:
        """Resolve ``self.state`` against a concrete states collection.

        Parameters
        ----------
        states_art : BaseStatesFile
            The incoming lambda-keyed collection.

        Returns
        -------
        str
            The normalized state key present in ``states_art.states``.

        Raises
        ------
        ValueError
            If the collection is empty, or the explicit lambda is absent.
        """
        keys = sorted(states_art.keys(), key=float)
        if not keys:
            err_msg = f"{self.id} received an empty states collection: {states_art}."
            self.node_logger.error(err_msg)
            raise ValueError(err_msg)
        if self.state == STATE_FIRST:
            return keys[0]
        if self.state == STATE_LAST:
            return keys[-1]
        normalised = f"{float(self.state):.{states_art.decimals}f}"
        if normalised not in states_art.states:
            err_msg = (
                f"{self.id} requested lambda '{self.state}' (normalised '{normalised}') "
                f"which is not present. Available states: {keys}."
            )
            self.node_logger.error(err_msg)
            raise ValueError(err_msg)
        return normalised

    @staticmethod
    def _read_provenance(input_artifacts: ArtifactContainer) -> dict[str, Any]:
        """Read ``stage``/``trial``/``reverse`` off the input ``BaseMdoutStates``."""
        provenance: dict[str, Any] = {}
        mdout_states = input_artifacts.get("BaseMdoutStates")
        if mdout_states is None:
            return provenance
        if isinstance(mdout_states, list):
            mdout_states = mdout_states[0]
        for attr in _PROVENANCE_ATTRS:
            value = getattr(mdout_states, attr, None)
            if value is not None:
                provenance[attr] = value
        return provenance

    @staticmethod
    def _stamp(artifact: BaseArtifact, provenance: dict[str, Any]) -> BaseArtifact:
        """Copy the provenance mapping onto ``artifact`` as plain attributes."""
        for key, value in provenance.items():
            setattr(artifact, key, value)
        return artifact

    def _select_states_artifact(self) -> BaseStatesFile:
        """Return the single ``BaseTrajectoryStatesFile`` in the filtered inputs."""
        states = self.input_artifacts.get_as_list("BaseTrajectoryStatesFile")
        if not states:
            err_msg = f"{self.id} received no BaseTrajectoryStatesFile input. Got: {list(self.input_artifacts.keys())}."
            self.node_logger.error(err_msg)
            raise ValueError(err_msg)
        if len(states) > 1:
            err_msg = (
                f"{self.id} can only slice one BaseTrajectoryStatesFile at a time. "
                f"Got {len(states)}: {[str(s) for s in states]}. Use a Filter on one of its parents."
            )
            self.node_logger.error(err_msg)
            raise ValueError(err_msg)
        return states[0]

    def _run(
        self,
        *args,
        cwd: dirpath_t,
        sysname: str,
        **kwargs,
    ) -> ArtifactContainer:
        """Slice the requested window and forward topology plus reference.

        Parameters
        ----------
        cwd : dirpath_t
            Pipeline working directory (unused; the node writes into ``work_dir``).
        sysname : str
            System identifier for the emitted container.

        Returns
        -------
        ArtifactContainer
            Container holding one ``BaseTrajectoryFile``, one
            ``BaseTopologyFile`` and (when available) one
            ``BaseStructureReferenceFile``, all stamped with the resolved
            lambda and the upstream ``stage``/``trial``/``reverse``.
        """
        del args, cwd, kwargs

        states_art = self._select_states_artifact()
        state_key = self.resolve_state_key(states_art)
        provenance = self._read_provenance(self.input_artifacts)
        provenance["lambda_value"] = state_key
        self.lambda_value = state_key

        concrete_art = states_art.get_state(state_key, raw=False)
        # Reuse `BaseArtifactFile.copy_to`: it copies every `filepath*`-prefixed attribute (so
        # companion files of multi-file trajectory types survive), preserves metadata via
        # `shutil.copy2`, and deep-clones the instance rather than rebuilding it from one path.
        traj_artifact = concrete_art.copy_to(self.work_dir, may_be_samefile=True)
        out_traj = Path(traj_artifact.filepath)
        self.node_logger.info(f"{self.id} sliced lambda '{state_key}' from {states_art.filepath.name} -> {out_traj}")

        out_artifacts: list[BaseArtifact] = [self._stamp(traj_artifact, provenance)]

        topology = self.input_artifacts["BaseTopologyFile"]
        if isinstance(topology, list):
            topology = topology[0]
        out_artifacts.append(self._stamp(topology.copy_to(self.work_dir, may_be_samefile=True), provenance))

        reference: Optional[BaseArtifact] = self.input_artifacts.get("BaseStructureReferenceFile")
        if isinstance(reference, list):
            reference = reference[0]
        if reference is not None:
            out_artifacts.append(self._stamp(reference.copy_to(self.work_dir, may_be_samefile=True), provenance))
        else:
            self.node_logger.info(f"{self.id} got no BaseStructureReferenceFile; downstream nodes must not require it.")

        self.output_artifacts = ArtifactContainer(sysname, out_artifacts)
        return self.output_artifacts

    def _try_and_skip(self, sysname: str) -> bool:
        """Never skip: the window can only be resolved from live inputs."""
        raise NotImplementedError

    def fill_output_artifacts(self, sysname: str) -> ArtifactContainer:
        """Never reconstructible without inputs; see :meth:`_try_and_skip`."""
        raise NotImplementedError
