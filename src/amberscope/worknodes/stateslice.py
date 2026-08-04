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
4. **The trajectory is symlinked, not copied, by default.**  A default
   ``FlowABFEProduction`` injection creates 12 slices; copying GB-scale ``.nc``
   files that many times buys nothing, since every analysis worknode reads the
   trajectory in place.  See ``link_trajectory`` on :class:`ScopeStateSlice` for
   the three modes and the two hazards symlinks introduce.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Literal, Optional, Union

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

__all__ = (
    "ScopeStateSlice",
    "STATE_FIRST",
    "STATE_LAST",
    "LINK_AUTO",
    "LINK_ALWAYS",
    "LINK_NEVER",
    "lambda_tag",
)

STATE_FIRST = "first"
STATE_LAST = "last"

#: How :class:`ScopeStateSlice` materializes the sliced trajectory into ``work_dir``.
LinkTrajectory = Literal["auto", "always", "never"]

LINK_AUTO: LinkTrajectory = "auto"
LINK_ALWAYS: LinkTrajectory = "always"
LINK_NEVER: LinkTrajectory = "never"
_LINK_MODES: tuple[LinkTrajectory, ...] = (LINK_AUTO, LINK_ALWAYS, LINK_NEVER)

#: Attributes copied off the input ``BaseMdoutStates`` onto every emitted artifact.
_PROVENANCE_ATTRS = ("stage", "trial", "reverse")


def _iter_artifact_filepaths(artifact: BaseArtifact) -> list[Path]:
    """Return every ``filepath*``-prefixed :class:`~pathlib.Path` attribute of ``artifact``.

    Mirrors ``amberstudio.artifacts.baseartifact._iter_prefixed_filepath_attrs`` without
    importing a private symbol.  Used only to *post-process* links that
    ``BaseArtifactFile.symlink_to`` already created -- never to create them.
    """
    return [value for name, value in vars(artifact).items() if name.startswith("filepath") and isinstance(value, Path)]


def _relink_relative(artifact: BaseArtifact) -> None:
    """Rewrite the absolute links created by ``symlink_to`` as parent-relative links.

    ``BaseArtifactFile.symlink_to`` writes the target verbatim, i.e. absolute
    (``amberstudio/src/amberstudio/artifacts/baseartifact.py:168``).  Absolute targets break
    as soon as the pipeline tree is moved or archived, so every freshly created link is
    replaced by an equivalent one whose target is relative to the link's own directory.

    Paths that are not symlinks are left untouched.  That covers the same-directory
    short-circuit in ``_materialize_single_path`` (``baseartifact.py:135``), which creates no
    link at all.

    Parameters
    ----------
    artifact : BaseArtifact
        The clone returned by ``symlink_to``; its ``filepath*`` attributes point at the
        newly created links.
    """
    for path in _iter_artifact_filepaths(artifact):
        if not path.is_symlink():
            continue
        target = Path(os.readlink(path))
        if not target.is_absolute():
            continue
        path.unlink()
        path.symlink_to(os.path.relpath(target, start=path.parent))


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
    link_trajectory : {"auto", "always", "never"}, default ``"auto"``
        How the sliced trajectory is materialized into ``work_dir``:

        * ``"auto"`` -- symlink when ``self.remote_server is None``, copy otherwise.
        * ``"always"`` -- always symlink, even for remote execution.  Only correct when
          the transfer layer dereferences links (amberstudio's rsync helper passes ``-L``
          only for directories literally named ``Root``, so a plain remote run would ship
          a dangling link).
        * ``"never"`` -- always copy; the pre-existing behaviour and the escape hatch.

        Topology and structure reference are **always** copied, in every mode.
    **kwargs
        Keyword arguments forwarded to :class:`BaseSingleWorkNode`.

    Raises
    ------
    ValueError
        If ``state`` is a string that is neither ``"first"``/``"last"`` nor
        convertible to ``float``, or if ``link_trajectory`` is not one of
        ``"auto"``/``"always"``/``"never"``.

    Notes
    -----
    Symlinked trajectories carry two hazards that are **documented, not fixed**:

    1. **Checkpoint restore becomes coupled to the source file's lifetime.**
       ``amberstudio.checkpoint`` validates restored artifacts with ``Path.exists()``
       (``amberstudio/src/amberstudio/checkpoint.py:376``), which *follows* links.  Deleting
       or archiving the upstream lambda-window trajectory therefore invalidates checkpoint
       restore for the **whole pipeline** (``InvalidPipeline`` unless ``force_restart=True``),
       not merely for this node.  Copying does not have this failure mode.
    2. **Write-through aliasing.**  The emitted link points at the real upstream window
       trajectory.  Consumers of ``ScopeStateSlice`` output must treat the trajectory as
       **read-only**; anything opening it for writing would clobber the source.  Every node in
       the current analysis chain only ever reads it through ``mda.Universe``.

    Link targets are rewritten to be relative to the link's own directory, so moving or
    archiving the pipeline tree keeps them valid.

    Examples
    --------
    >>> node = ScopeStateSlice("scope_slice_t1_complex_last", state="last")
    >>> node.state
    'last'
    >>> node.link_trajectory
    'auto'
    """

    def __init__(
        self,
        wnid: str,
        *args,
        state: Union[str, float] = STATE_FIRST,
        link_trajectory: LinkTrajectory = LINK_AUTO,
        **kwargs,
    ) -> None:
        super().__init__(wnid=wnid, *args, **kwargs)
        self.state = self._validate_state(state)
        self.link_trajectory = self._validate_link_trajectory(link_trajectory)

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

    def _validate_link_trajectory(self, link_trajectory: str) -> str:
        """Normalize and validate the requested trajectory materialization mode."""
        lowered = link_trajectory.lower() if isinstance(link_trajectory, str) else link_trajectory
        if lowered not in _LINK_MODES:
            err_msg = f"`link_trajectory` must be one of {_LINK_MODES}. Got: {link_trajectory!r}"
            if getattr(self, "node_logger", None) is not None:
                self.node_logger.error(err_msg)
            raise ValueError(err_msg)
        return lowered

    def _resolve_link_decision(self) -> tuple[bool, str]:
        """Return ``(should_link, reason)`` for the configured ``link_trajectory`` mode.

        Returns
        -------
        tuple of (bool, str)
            Whether the trajectory should be symlinked, and a human-readable reason
            recorded in ``node.log``.
        """
        if self.link_trajectory == LINK_NEVER:
            return False, "mode 'never' always copies"
        if self.link_trajectory == LINK_ALWAYS:
            return True, "mode 'always' links unconditionally"
        if self.remote_server is None:
            return True, "mode 'auto' and remote_server is None (local execution)"
        return False, f"mode 'auto' and remote_server={self.remote_server!r} (links do not survive transfer)"

    def _materialize_trajectory(self, artifact: BaseArtifact) -> BaseArtifact:
        """Symlink or copy the sliced window into ``work_dir`` per ``link_trajectory``.

        Symlinking reuses ``BaseArtifactFile.symlink_to`` -- which walks every
        ``filepath*``-prefixed attribute (so companion files of multi-file trajectory types
        survive) and deep-clones the instance -- and then rewrites the created links to be
        relative via :func:`_relink_relative`.
        """
        should_link, reason = self._resolve_link_decision()
        action = "symlinking" if should_link else "copying"
        self.node_logger.info(
            f"{self.id} {action} sliced trajectory: link_trajectory={self.link_trajectory!r}, {reason}."
        )
        if not should_link:
            self._clear_stale_links(artifact)
            return artifact.copy_to(self.work_dir, may_be_samefile=True)
        linked = artifact.symlink_to(self.work_dir)
        _relink_relative(linked)
        return linked

    def _clear_stale_links(self, artifact: BaseArtifact) -> None:
        """Remove any symlink this node left in ``work_dir`` on a previous run.

        Copying into a destination that is already a symlink is destructive:
        ``copy_to`` delegates to ``shutil.copy2``, which opens the destination with
        ``open(dst, "wb")`` and therefore writes *through* the link into whatever it
        aliases -- here the shared upstream production trajectory. amberstudio's
        ``_materialize_single_path`` unlinks a pre-existing destination on its symlink
        branch but not on its copy branch (``baseartifact.py:138-146`` vs ``:161-165``),
        and this node always re-runs because ``_try_and_skip`` raises, so a work_dir left
        over from an earlier ``"auto"``/``"always"`` run reaches that branch with a live
        link in place. Clearing it first makes the copy write a fresh regular file.
        """
        for source in _iter_artifact_filepaths(artifact):
            destination = self.work_dir / source.name
            if destination.is_symlink():
                destination.unlink()
                self.node_logger.info(f"{self.id} removed stale symlink before copying: {destination}")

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
        # Trajectories are the expensive artifact (GB-scale `.nc`), and every downstream
        # analysis node only ever reads them, so they are symlinked unless `link_trajectory`
        # or a remote server says otherwise.  Topology and reference stay real copies.
        traj_artifact = self._materialize_trajectory(concrete_art)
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
