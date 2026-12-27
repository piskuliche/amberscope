"""Replica-exchange walker-diffusion work nodes.

Eleven nodes over one Amber ``Remlog``: a replay root, eight analyses, a summary and a
report.  The numerics live in :mod:`amberscope.analysis.rem`; everything here is I/O,
provenance and the artifact contract.

Two shapes are worth knowing before changing anything:

**The replay is a separate node.**  :class:`ScopeREMWalkerTrajectory` parses the remlog
once and emits the walker trajectory plus the acceptance matrix; the other nine consume
*those*, not the log.  Otherwise nine nodes would each decompress the same ``.tar.zst``,
and the replay -- the one intermediate a human might want to inspect -- would exist only
inside each node's memory.  This is the same shape as
``ProteinLigandContacts -> ContactFrequencySummary``.

**Everything here is per target, not per (target, window).**  A remlog describes one whole
``LambdaMDRun``, so unlike the trajectory analyses there is nothing window-specific to
separate.  That is why :class:`ScopeREMReport` exists rather than REM cards being added to
``AnalysisHTMLReport``, which is built per ``(target, window)``: feeding one REM node into
every window's report would give it N successors and print the same diagnostic N times.

**Every output is indexed by exchange attempt, not by MD frame.**  A remlog has no
trajectory frames.  Consequently every tabular ``ScopeREM*`` artifact is declared
``ROW_SCOPE_REDUCTION``, carries no ``frame``/``time_ps`` pair, and is absent from
:data:`amberscope.worknodes.trialcollect._CSV_TYPES` -- so REM metrics never appear in
``ScopeTrialSummaryCSV``.  That is a *decision*, not an oversight, and it is the thing a
future contributor is most likely to "fix": ``ScopeTrialCollector`` builds a frame axis
from frame-dense MD sources and left-merges counts onto it, and doing that to an
exchange-indexed count yields a number that means nothing -- not an error, a wrong answer.
Regressions: ``tests/worknodes/test_rem.py::test_rem_outputs_never_reach_the_trial_collector``
and ``::test_every_rem_table_is_reduction_scoped_and_carries_no_frame_axis``.

Because the physical time between exchange attempts is not recorded on the ``Remlog``
(``LambdaMDRun`` knows it from the mdin ``numexchg``/``nstlim`` but does not stamp it),
every rate-producing node takes an ``exchange_interval`` parameter.  Left at its default
``1.0``, all rates are *per exchange attempt*; pass the real interval in picoseconds to
get rates per picosecond.  Under injection this is the spec's ``rem_exchange_interval``.

The 14 figures of the upstream package collapse to 8 computations here.  Grouping is by
shared calculation rather than by figure -- one node per figure would have several nodes
recomputing each other's work.
"""

from __future__ import annotations

import json
import logging
import math
import re
from pathlib import Path
from typing import Any, Optional

import numpy as np

from amberstudio.artifacts.baseartifact import ArtifactContainer
from amberstudio.artifacts.md import Remlog
from amberstudio.primitives import dirpath_t, filepath_t
from amberstudio.worknodes import BaseSingleWorkNode, worknodehelper
from amberstudio.worknodes.analysis.common import write_csv_rows

from amberscope.analysis import plot, rem, write_manifest
from amberscope.artifacts.analysis import (
    ScopeREMAcceptanceMatrixCSV,
    ScopeREMConvergenceCSV,
    ScopeREMDiffusionCSV,
    ScopeREMExchangeAcceptanceCSV,
    ScopeREMExchangeFluxCSV,
    ScopeREMOccupancyCSV,
    ScopeREMReplicaFlowCSV,
    ScopeREMReportHTML,
    ScopeREMRoundTripCSV,
    ScopeREMSummaryJSON,
    ScopeREMTraversalTimeCSV,
    ScopeREMWalkerDriftCSV,
    ScopeREMWalkerTrajectoryCSV,
)

__all__ = (
    "ScopeREMWalkerTrajectory",
    "ScopeREMWalkerDiffusion",
    "ScopeREMOccupancy",
    "ScopeREMExchangeAcceptance",
    "ScopeREMExchangeFlux",
    "ScopeREMReplicaFlow",
    "ScopeREMRoundTrips",
    "ScopeREMConvergence",
    "ScopeREMWalkerDrift",
    "ScopeREMSummary",
    "ScopeREMReport",
)

#: Index name of the wide replay matrices.  Not ``frame``: a remlog has no MD frames.
EXCHANGE_INDEX = "exchange"

#: What a system name may contain to be safe in an artifact filename.
#:
#: ``~`` is included deliberately: it is amberstudio's ``EDGE_SEPARATOR``
#: (``amberstudio.systems.EDGE_SEPARATOR``), so every RBFE/CBFE edge system directory is
#: named ``src~dst`` and that name arrives here verbatim as ``sysname``.  Excluding it made
#: :func:`_output_path` -- the choke point all eleven REM nodes go through -- raise on every
#: edge system, i.e. ``AnalysisSpec.rem()`` could never run on an RBFE or CBFE production
#: run at all.  ``~`` is an ordinary character in both POSIX filenames and S3 keys, and the
#: guard's actual job is to keep a path separator or a traversal fragment out of a name that
#: is interpolated into a filename; ``/`` remains excluded, which is the character that
#: could write outside ``work_dir``.
_SAFE_SYSNAME = re.compile(r"[A-Za-z0-9._~-]+")

#: Every REM CSV the report fans in over, in the order its cards are drawn.
REPORT_INPUT_TYPES: tuple[type, ...] = (
    ScopeREMExchangeAcceptanceCSV,
    ScopeREMReplicaFlowCSV,
    ScopeREMConvergenceCSV,
    ScopeREMTraversalTimeCSV,
    ScopeREMExchangeFluxCSV,
    ScopeREMWalkerDriftCSV,
    ScopeREMRoundTripCSV,
    ScopeREMOccupancyCSV,
    ScopeREMDiffusionCSV,
)


# --------------------------------------------------------------------------- helpers


def _output_path(work_dir: dirpath_t, artifact_type: type, sysname: str) -> Path:
    """Return ``{prefix}_{sysname}{suffix}`` inside ``work_dir``.

    The system name is part of the filename because these artifacts travel to
    ``flow.leaf``, whose ``WorkNodeDummy`` copies every input into one directory --
    contract rule 7.  ``(prefix, suffix)`` is unchanged by it, so
    ``ArtifactRegistry.create_instance_by_filename`` still resolves the class.

    ``sysname`` is validated here because this is the single choke point for all eleven
    nodes: a separator or ``..`` would write the artifact outside ``work_dir``, and a
    fragment resembling a prefix or suffix would make filename-driven class resolution
    pick the wrong artifact.
    """
    if not _SAFE_SYSNAME.fullmatch(sysname):
        raise ValueError(f"sysname must match {_SAFE_SYSNAME.pattern} to be safe in a filename. Got: {sysname!r}")
    prefix = getattr(artifact_type, "prefix")
    suffix = getattr(artifact_type, "suffix")
    return Path(work_dir) / f"{prefix}_{sysname}{suffix}"


def _blank(value: float) -> Any:
    """Render ``nan``/``inf`` as an empty CSV cell rather than the string ``"nan"``.

    A blank reads as "undefined here" to every consumer including a spreadsheet;
    ``nan`` reads as a value to some of them.  The endpoints of the ladder produce these
    by construction -- there is no upward boundary above the top window.
    """
    number = float(value)
    return "" if math.isnan(number) or math.isinf(number) else f"{number:.6f}"


def _read_trajectory(path: filepath_t) -> np.ndarray:
    """Read a walker-trajectory CSV back into the integer array the analyses take."""
    import pandas as pd

    frame = pd.read_csv(Path(path), header=0, index_col=0)
    return frame.to_numpy(dtype=int)


def _read_acceptance(path: filepath_t) -> np.ndarray:
    """Read an acceptance-matrix CSV back, restoring ``nan`` for "no attempt"."""
    import pandas as pd

    frame = pd.read_csv(Path(path), header=0, index_col=0)
    return frame.to_numpy(dtype=float)


def _write_trajectory(path: Path, traj: np.ndarray) -> None:
    import pandas as pd

    frame = pd.DataFrame(traj, columns=[f"walker_{k + 1}" for k in range(traj.shape[1])])
    frame.index.name = EXCHANGE_INDEX
    frame.to_csv(path)


def _write_acceptance(path: Path, accept: np.ndarray) -> None:
    import pandas as pd

    frame = pd.DataFrame(accept, columns=[f"window_{w + 1}" for w in range(accept.shape[1])])
    frame.index.name = EXCHANGE_INDEX
    frame.to_csv(path)


def _require(path: Optional[Path], node: BaseSingleWorkNode, label: str) -> Path:
    """Raise ``FileNotFoundError`` naming ``label`` when an expected output is absent.

    This is what makes ``_try_and_skip`` work: a completed node's outputs are all present,
    so ``fill_output_artifacts`` succeeds and the node is skipped.
    """
    if path is None or not path.exists():
        err_msg = f"Expected {node.__class__.__name__} output not found: {label}"
        # DEBUG, not ERROR: `_try_and_skip` calls `fill_output_artifacts` speculatively to
        # ask "has this already run?", so on a *fresh* run every one of the eleven REM nodes
        # reaches here once, before going on to succeed. Logging that at ERROR made a healthy
        # run look like a failed one. A genuine failure still surfaces -- the exception
        # propagates out of `_run` and the scheduler reports it -- so nothing is hidden.
        node.node_logger.debug(err_msg)
        raise FileNotFoundError(err_msg)
    return path


class _REMNodeMixin:
    """Shared ``_run`` scaffolding for the nodes that consume the replayed trajectory.

    Deliberately a mixin holding only helpers, never the four template methods:
    ``WorkNodeRegistryMeta`` validates ``__init__`` / ``_run`` / ``_try_and_skip`` /
    ``fill_output_artifacts`` against ``TemplateWorkNode`` on every class, and inheriting
    them would make each subclass's contract invisible at its own definition.
    """

    def _trajectory(self) -> np.ndarray:
        return _read_trajectory(Path(self.input_artifacts["ScopeREMWalkerTrajectoryCSV"]))  # type: ignore[attr-defined]

    def _acceptance(self) -> np.ndarray:
        return _read_acceptance(Path(self.input_artifacts["ScopeREMAcceptanceMatrixCSV"]))  # type: ignore[attr-defined]

    def _warn(self, message: str) -> None:
        """Route the vendored core's consistency check into ``node.log``."""
        self.node_logger.warning(message)  # type: ignore[attr-defined]


def _init_logger(node: BaseSingleWorkNode) -> logging.Logger:
    """Return a logger usable during ``__init__``.

    ``node_logger`` is only bound once the node runs, so constructor validation -- which
    must happen in ``__init__``, never deferred to ``_run`` -- would raise
    ``AttributeError`` on ``None`` instead of the ``ValueError`` it means to.  Same
    fallback ``ContactFrequencySummary.__init__`` uses.
    """
    return node.node_logger or logging.getLogger(__name__)


def _validate_exchange_interval(node: BaseSingleWorkNode, exchange_interval: float) -> float:
    if exchange_interval <= 0:
        err_msg = f"exchange_interval must be > 0. Got: {exchange_interval}"
        _init_logger(node).error(err_msg)
        raise ValueError(err_msg)
    return float(exchange_interval)


# ------------------------------------------------------------------------ replay root


@worknodehelper(
    file_exists=True,
    input_artifact_types=(Remlog,),
    output_artifact_types=(ScopeREMWalkerTrajectoryCSV, ScopeREMAcceptanceMatrixCSV),
)
class ScopeREMWalkerTrajectory(BaseSingleWorkNode):
    """Replay a remlog's accepted swaps into per-walker position trajectories.

    The root of the REM family.  Every other ``ScopeREM*`` node consumes this node's two
    outputs rather than the log, so the log is decompressed and parsed exactly once.

    Parameters
    ----------
    wnid : str
        Work node identifier.
    *args
        Positional arguments forwarded to :class:`BaseSingleWorkNode`.
    **kwargs
        Keyword arguments forwarded to :class:`BaseSingleWorkNode`.
    """

    def __init__(self, wnid: str, *args, **kwargs) -> None:
        super().__init__(wnid=wnid, *args, **kwargs)

    def _run(self, *, cwd: dirpath_t, sysname: str, binpath: Optional[filepath_t] = None, **kwargs) -> Any:
        del cwd, binpath, kwargs
        traj_path = _output_path(self.work_dir, ScopeREMWalkerTrajectoryCSV, sysname)
        accept_path = _output_path(self.work_dir, ScopeREMAcceptanceMatrixCSV, sysname)
        if self.skippable and self._try_and_skip(sysname, traj_path=traj_path, accept_path=accept_path):
            return self.output_artifacts  # type: ignore[has-type]

        log_path = Path(self.input_artifacts["Remlog"])
        traj, accept = rem.parse_log_with_acceptance(log_path)
        self.node_logger.info(f"Replayed {traj.shape[0] - 1} exchanges over {traj.shape[1]} windows from {log_path}.")

        _write_trajectory(traj_path, traj)
        _write_acceptance(accept_path, accept)

        self.output_artifacts = self.fill_output_artifacts(sysname, traj_path=traj_path, accept_path=accept_path)
        return self.output_artifacts

    def _try_and_skip(self, sysname: str, *, traj_path: Path, accept_path: Path) -> bool:
        try:
            self.output_artifacts = self.fill_output_artifacts(sysname, traj_path=traj_path, accept_path=accept_path)
        except (FileNotFoundError, ValueError) as exc:
            self.node_logger.debug(f"Can't skip {self.id}. Got: {exc}")
            return False
        self.node_logger.info(f"Skipped {self.id} WorkNode.")
        return True

    def fill_output_artifacts(self, sysname: str, *, traj_path: Path, accept_path: Path) -> ArtifactContainer:
        """Wrap the replayed trajectory and acceptance matrix as declared outputs.

        Also writes the sidecar ``scope-manifest_{sysname}_{node_id}.json``.  The
        manifest is deliberately **not** returned in the container and not declared in
        ``output_artifact_types``: it is derived, and putting it on the artifact graph
        would make every fan-in consumer unschedulable.

        Raises ``FileNotFoundError`` (via ``_require``) when an expected file is absent,
        which is how ``_try_and_skip`` decides a completed run cannot be reused.
        """
        artifacts: list[Any] = [
            ScopeREMWalkerTrajectoryCSV(_require(traj_path, self, traj_path.name)),
            ScopeREMAcceptanceMatrixCSV(_require(accept_path, self, accept_path.name)),
        ]
        container = ArtifactContainer(sysname, artifacts)
        write_manifest(self.work_dir, container, sysname=sysname, node_id=self.id)
        return container


# -------------------------------------------------------------------------- analyses


@worknodehelper(
    file_exists=True,
    input_artifact_types=(ScopeREMWalkerTrajectoryCSV,),
    output_artifact_types=(ScopeREMDiffusionCSV,),
)
class ScopeREMWalkerDiffusion(_REMNodeMixin, BaseSingleWorkNode):
    """Squared displacement of each walker from its starting window, over exchanges.

    The most direct diffusion diagnostic in the family.  A healthy ladder has walkers
    that wander freely, so the mean squared displacement grows roughly linearly in the
    exchange count; a ladder with a bottleneck has walkers pinned near where they
    started, and the curve flattens.  A flat MSD means the replica-exchange machinery
    is buying nothing, however clean the per-window trajectories look.

    Input: :class:`~amberscope.artifacts.analysis.ScopeREMWalkerTrajectoryCSV` from the
    single :class:`ScopeREMWalkerTrajectory` predecessor.
    Output: :class:`~amberscope.artifacts.analysis.ScopeREMDiffusionCSV`, one row per
    ``(start_window, exchange)``.

    Parameters
    ----------
    wnid : str
        Work node identifier.
    *args, **kwargs
        Forwarded to :class:`~amberstudio.worknodes.BaseSingleWorkNode`.
    """

    def __init__(self, wnid: str, *args, **kwargs) -> None:
        super().__init__(wnid=wnid, *args, **kwargs)

    def _run(self, *, cwd: dirpath_t, sysname: str, binpath: Optional[filepath_t] = None, **kwargs) -> Any:
        del cwd, binpath, kwargs
        out_csv = _output_path(self.work_dir, ScopeREMDiffusionCSV, sysname)
        if self.skippable and self._try_and_skip(sysname, out_csv=out_csv):
            return self.output_artifacts  # type: ignore[has-type]

        traj = self._trajectory()
        displacement = rem.msd(traj)
        rows = [
            [window + 1, exchange, f"{float(displacement[window, exchange]):.6f}"]
            for window in range(displacement.shape[0])
            for exchange in range(displacement.shape[1])
        ]
        write_csv_rows(out_csv, ["start_window", "exchange", "squared_displacement"], rows)

        self.output_artifacts = self.fill_output_artifacts(sysname, out_csv=out_csv)
        return self.output_artifacts

    def _try_and_skip(self, sysname: str, *, out_csv: Path) -> bool:
        try:
            self.output_artifacts = self.fill_output_artifacts(sysname, out_csv=out_csv)
        except (FileNotFoundError, ValueError) as exc:
            self.node_logger.debug(f"Can't skip {self.id}. Got: {exc}")
            return False
        self.node_logger.info(f"Skipped {self.id} WorkNode.")
        return True

    def fill_output_artifacts(self, sysname: str, *, out_csv: Path) -> ArtifactContainer:
        """Wrap the squared-displacement CSV as this node's declared output.

        Also writes the derived, off-graph manifest sidecar.

        Raises ``FileNotFoundError`` (via ``_require``) when an expected file is absent,
        which is how ``_try_and_skip`` decides a completed run cannot be reused.
        """
        container = ArtifactContainer(sysname, [ScopeREMDiffusionCSV(_require(out_csv, self, out_csv.name))])
        write_manifest(self.work_dir, container, sysname=sysname, node_id=self.id)
        return container


@worknodehelper(
    file_exists=True,
    input_artifact_types=(ScopeREMWalkerTrajectoryCSV,),
    output_artifact_types=(ScopeREMOccupancyCSV,),
)
class ScopeREMOccupancy(_REMNodeMixin, BaseSingleWorkNode):
    """Window-occupancy distribution for each starting window.

    Where each walker actually spent its time.  A well-mixed ladder gives every walker
    a near-uniform occupancy over all windows; a walker whose occupancy is concentrated
    on the two or three windows around its origin never crossed the ladder, which is a
    sampling failure the per-window trajectories cannot reveal on their own.  Reading
    this alongside :class:`ScopeREMWalkerDiffusion` separates "slow but mixing" from
    "not mixing".

    Input: :class:`~amberscope.artifacts.analysis.ScopeREMWalkerTrajectoryCSV`.
    Output: :class:`~amberscope.artifacts.analysis.ScopeREMOccupancyCSV`, one row per
    ``(start_window, window)`` pair with its occupancy probability.

    Parameters
    ----------
    wnid : str
        Work node identifier.
    *args, **kwargs
        Forwarded to :class:`~amberstudio.worknodes.BaseSingleWorkNode`.
    """

    def __init__(self, wnid: str, *args, **kwargs) -> None:
        super().__init__(wnid=wnid, *args, **kwargs)

    def _run(self, *, cwd: dirpath_t, sysname: str, binpath: Optional[filepath_t] = None, **kwargs) -> Any:
        del cwd, binpath, kwargs
        out_csv = _output_path(self.work_dir, ScopeREMOccupancyCSV, sysname)
        if self.skippable and self._try_and_skip(sysname, out_csv=out_csv):
            return self.output_artifacts  # type: ignore[has-type]

        probabilities = rem.occupancy_probabilities(self._trajectory())
        rows = [
            [start + 1, window + 1, f"{float(probabilities[start, window]):.6f}"]
            for start in range(probabilities.shape[0])
            for window in range(probabilities.shape[1])
        ]
        write_csv_rows(out_csv, ["start_window", "window", "occupancy_fraction"], rows)

        self.output_artifacts = self.fill_output_artifacts(sysname, out_csv=out_csv)
        return self.output_artifacts

    def _try_and_skip(self, sysname: str, *, out_csv: Path) -> bool:
        try:
            self.output_artifacts = self.fill_output_artifacts(sysname, out_csv=out_csv)
        except (FileNotFoundError, ValueError) as exc:
            self.node_logger.debug(f"Can't skip {self.id}. Got: {exc}")
            return False
        self.node_logger.info(f"Skipped {self.id} WorkNode.")
        return True

    def fill_output_artifacts(self, sysname: str, *, out_csv: Path) -> ArtifactContainer:
        """Wrap the occupancy CSV as this node's declared output.

        Also writes the derived, off-graph manifest sidecar.

        Raises ``FileNotFoundError`` (via ``_require``) when an expected file is absent,
        which is how ``_try_and_skip`` decides a completed run cannot be reused.
        """
        container = ArtifactContainer(sysname, [ScopeREMOccupancyCSV(_require(out_csv, self, out_csv.name))])
        write_manifest(self.work_dir, container, sysname=sysname, node_id=self.id)
        return container


@worknodehelper(
    file_exists=True,
    input_artifact_types=(ScopeREMWalkerTrajectoryCSV, ScopeREMAcceptanceMatrixCSV),
    output_artifact_types=(ScopeREMExchangeAcceptanceCSV,),
)
class ScopeREMExchangeAcceptance(_REMNodeMixin, BaseSingleWorkNode):
    """Conditional exchange acceptance ``P(accept | walker, window)``.

    The per-boundary acceptance rate is what a ladder is *tuned* on: too low and walkers
    cannot cross, too high and the windows are redundantly close and the ladder is
    longer than it needs to be.  Resolving it per walker as well as per window is what
    distinguishes a globally bad boundary from a single walker stuck against one.

    Inputs: :class:`~amberscope.artifacts.analysis.ScopeREMWalkerTrajectoryCSV` **and**
    :class:`~amberscope.artifacts.analysis.ScopeREMAcceptanceMatrixCSV`.  Both come from
    the single :class:`ScopeREMWalkerTrajectory` predecessor, so the one-predecessor
    invariant still holds: two artifact types, one parent.
    Output: :class:`~amberscope.artifacts.analysis.ScopeREMExchangeAcceptanceCSV`.

    Parameters
    ----------
    wnid : str
        Work node identifier.
    *args, **kwargs
        Forwarded to :class:`~amberstudio.worknodes.BaseSingleWorkNode`.
    """

    def __init__(self, wnid: str, *args, **kwargs) -> None:
        super().__init__(wnid=wnid, *args, **kwargs)

    def _run(self, *, cwd: dirpath_t, sysname: str, binpath: Optional[filepath_t] = None, **kwargs) -> Any:
        del cwd, binpath, kwargs
        out_csv = _output_path(self.work_dir, ScopeREMExchangeAcceptanceCSV, sysname)
        if self.skippable and self._try_and_skip(sysname, out_csv=out_csv):
            return self.output_artifacts  # type: ignore[has-type]

        probability, attempts, _ = rem.exchange_probability_by_walker(self._trajectory(), self._acceptance())
        rows = [
            [walker + 1, window + 1, int(attempts[walker, window]), _blank(probability[walker, window])]
            for walker in range(probability.shape[0])
            for window in range(probability.shape[1])
        ]
        write_csv_rows(out_csv, ["walker", "window", "attempts_count", "acceptance_fraction"], rows)

        self.output_artifacts = self.fill_output_artifacts(sysname, out_csv=out_csv)
        return self.output_artifacts

    def _try_and_skip(self, sysname: str, *, out_csv: Path) -> bool:
        try:
            self.output_artifacts = self.fill_output_artifacts(sysname, out_csv=out_csv)
        except (FileNotFoundError, ValueError) as exc:
            self.node_logger.debug(f"Can't skip {self.id}. Got: {exc}")
            return False
        self.node_logger.info(f"Skipped {self.id} WorkNode.")
        return True

    def fill_output_artifacts(self, sysname: str, *, out_csv: Path) -> ArtifactContainer:
        """Wrap the acceptance CSV as this node's declared output.

        Also writes the derived, off-graph manifest sidecar.

        Raises ``FileNotFoundError`` (via ``_require``) when an expected file is absent,
        which is how ``_try_and_skip`` decides a completed run cannot be reused.
        """
        container = ArtifactContainer(sysname, [ScopeREMExchangeAcceptanceCSV(_require(out_csv, self, out_csv.name))])
        write_manifest(self.work_dir, container, sysname=sysname, node_id=self.id)
        return container


@worknodehelper(
    file_exists=True,
    input_artifact_types=(ScopeREMWalkerTrajectoryCSV,),
    output_artifact_types=(ScopeREMExchangeFluxCSV,),
)
class ScopeREMExchangeFlux(_REMNodeMixin, BaseSingleWorkNode):
    """Per-window rate constants and per-boundary walker flux.

    Parameters
    ----------
    exchange_interval : float, default 1.0
        Time between exchange attempts.  Left at ``1.0``, rates are per attempt.  The
        physical interval is derivable from the mdin ``numexchg``/``nstlim``, which
        ``LambdaMDRun`` knows but does not stamp on the ``Remlog``, so it is a parameter
        here rather than something this node can discover.
    """

    def __init__(self, wnid: str, *args, exchange_interval: float = 1.0, **kwargs) -> None:
        super().__init__(wnid=wnid, *args, **kwargs)
        self.exchange_interval = _validate_exchange_interval(self, exchange_interval)

    def _run(self, *, cwd: dirpath_t, sysname: str, binpath: Optional[filepath_t] = None, **kwargs) -> Any:
        del cwd, binpath, kwargs
        out_csv = _output_path(self.work_dir, ScopeREMExchangeFluxCSV, sysname)
        if self.skippable and self._try_and_skip(sysname, out_csv=out_csv):
            return self.output_artifacts  # type: ignore[has-type]

        flux = rem.exchange_flux(self._trajectory(), exchange_interval=self.exchange_interval, warn=self._warn)
        n_windows = len(flux.residence)
        # Boundary-indexed quantities are stored at their *lower* window and left blank
        # for the top one, which is the shape upstream's per-window table uses.
        rows = []
        for index in range(n_windows):
            boundary = index < n_windows - 1
            rows.append(
                [
                    index + 1,
                    int(flux.residence[index]),
                    _blank(flux.k_up[index]),
                    _blank(flux.k_down[index]),
                    int(flux.up_crossings[index]) if boundary else "",
                    int(flux.down_crossings[index]) if boundary else "",
                    _blank(flux.net_flux[index]) if boundary else "",
                    _blank(flux.gross_flux[index]) if boundary else "",
                ]
            )
        write_csv_rows(
            out_csv,
            [
                "window",
                "residence_count",
                "k_up_per_attempt",
                "k_down_per_attempt",
                "up_crossings_count",
                "down_crossings_count",
                "net_flux_per_attempt",
                "gross_flux_per_attempt",
            ],
            rows,
        )

        self.output_artifacts = self.fill_output_artifacts(sysname, out_csv=out_csv)
        return self.output_artifacts

    def _try_and_skip(self, sysname: str, *, out_csv: Path) -> bool:
        try:
            self.output_artifacts = self.fill_output_artifacts(sysname, out_csv=out_csv)
        except (FileNotFoundError, ValueError) as exc:
            self.node_logger.debug(f"Can't skip {self.id}. Got: {exc}")
            return False
        self.node_logger.info(f"Skipped {self.id} WorkNode.")
        return True

    def fill_output_artifacts(self, sysname: str, *, out_csv: Path) -> ArtifactContainer:
        """Wrap the flux/rate-constant CSV as this node's declared output.

        Also writes the derived, off-graph manifest sidecar.

        Raises ``FileNotFoundError`` (via ``_require``) when an expected file is absent,
        which is how ``_try_and_skip`` decides a completed run cannot be reused.
        """
        container = ArtifactContainer(sysname, [ScopeREMExchangeFluxCSV(_require(out_csv, self, out_csv.name))])
        write_manifest(self.work_dir, container, sysname=sysname, node_id=self.id)
        return container


@worknodehelper(
    file_exists=True,
    input_artifact_types=(ScopeREMWalkerTrajectoryCSV,),
    output_artifact_types=(ScopeREMReplicaFlowCSV,),
)
class ScopeREMReplicaFlow(_REMNodeMixin, BaseSingleWorkNode):
    """Trebst-Troyer replica flow and the window-density reweighting it suggests.

    Labels each walker by the ladder end it most recently visited, then measures the
    net current of "up-going" walkers through each window.  In a ladder with no
    bottleneck that fraction falls linearly from 1 to 0 across the windows; a steep
    local drop marks a boundary the walkers struggle to cross, and the size of each
    drop is what the Trebst-Troyer prescription turns into a *suggested* window
    density -- add windows where the drop is steep.  The suggestion is blank at a
    boundary where the fraction does not fall, which only happens when too few walkers
    have crossed the ladder for the profile to be trusted.  This is the one diagnostic here that tells you what to
    change, not just that something is wrong.

    Input: :class:`~amberscope.artifacts.analysis.ScopeREMWalkerTrajectoryCSV`.
    Output: :class:`~amberscope.artifacts.analysis.ScopeREMReplicaFlowCSV`.

    Parameters
    ----------
    wnid : str
        Work node identifier.
    exchange_interval : float, default 1.0
        Time between exchange attempts; sets the units of the current and round-trip
        rate.  At the default, rates are per exchange attempt.
    *args, **kwargs
        Forwarded to :class:`~amberstudio.worknodes.BaseSingleWorkNode`.

    Notes
    -----
    Direction labels are undefined until a walker has touched an end of the ladder, so
    the earliest exchanges are unlabeled and contribute nothing.  That is also why
    :class:`ScopeREMConvergence`, which recomputes this per block, gets noisier as the
    block count rises.
    """

    def __init__(self, wnid: str, *args, exchange_interval: float = 1.0, **kwargs) -> None:
        super().__init__(wnid=wnid, *args, **kwargs)
        self.exchange_interval = _validate_exchange_interval(self, exchange_interval)

    def _run(self, *, cwd: dirpath_t, sysname: str, binpath: Optional[filepath_t] = None, **kwargs) -> Any:
        del cwd, binpath, kwargs
        out_csv = _output_path(self.work_dir, ScopeREMReplicaFlowCSV, sysname)
        if self.skippable and self._try_and_skip(sysname, out_csv=out_csv):
            return self.output_artifacts  # type: ignore[has-type]

        flow = rem.replica_flow(self._trajectory(), exchange_interval=self.exchange_interval)
        n_windows = len(flow.f_up)
        rows = []
        for index in range(n_windows):
            boundary = index < n_windows - 1
            rows.append(
                [
                    index + 1,
                    _blank(flow.f_up[index]),
                    int(flow.n_up[index]),
                    int(flow.n_down[index]),
                    _blank(flow.f_drop[index]) if boundary else "",
                    _blank(flow.up_current[index]) if boundary else "",
                    _blank(flow.diffusivity[index]) if boundary else "",
                    _blank(flow.optimal_density[index]) if boundary else "",
                ]
            )
        write_csv_rows(
            out_csv,
            [
                "window",
                "f_up_fraction",
                "n_up_count",
                "n_down_count",
                "f_drop_fraction",
                "up_current_per_attempt",
                "diffusivity",
                "optimal_density",
            ],
            rows,
        )
        bottleneck = _bottleneck_boundary(flow) or 0
        self.node_logger.info(
            f"Replica flow: {flow.traversals} end-to-end traversals ({flow.round_trips} round trips), "
            f"largest flow drop at the boundary between windows {bottleneck} and {bottleneck + 1}."
        )

        self.output_artifacts = self.fill_output_artifacts(sysname, out_csv=out_csv)
        return self.output_artifacts

    def _try_and_skip(self, sysname: str, *, out_csv: Path) -> bool:
        try:
            self.output_artifacts = self.fill_output_artifacts(sysname, out_csv=out_csv)
        except (FileNotFoundError, ValueError) as exc:
            self.node_logger.debug(f"Can't skip {self.id}. Got: {exc}")
            return False
        self.node_logger.info(f"Skipped {self.id} WorkNode.")
        return True

    def fill_output_artifacts(self, sysname: str, *, out_csv: Path) -> ArtifactContainer:
        """Wrap the replica-flow CSV as this node's declared output.

        Also writes the derived, off-graph manifest sidecar.

        Raises ``FileNotFoundError`` (via ``_require``) when an expected file is absent,
        which is how ``_try_and_skip`` decides a completed run cannot be reused.
        """
        container = ArtifactContainer(sysname, [ScopeREMReplicaFlowCSV(_require(out_csv, self, out_csv.name))])
        write_manifest(self.work_dir, container, sysname=sysname, node_id=self.id)
        return container


@worknodehelper(
    file_exists=True,
    input_artifact_types=(ScopeREMWalkerTrajectoryCSV,),
    output_artifact_types=(ScopeREMRoundTripCSV, ScopeREMTraversalTimeCSV),
)
class ScopeREMRoundTrips(_REMNodeMixin, BaseSingleWorkNode):
    """Traversal and round-trip counts per starting window, and the pooled traversal durations.

    A **traversal** is one walker travelling from one end of the ladder to the other.
    A **round trip** is one walker travelling to the other end and back: two
    traversals.  The round trip is the standard unit of replica-exchange throughput: the number of
    independent samples the ladder actually delivered is bounded by how many round
    trips it completed, and a run with none of them has gained nothing from exchange
    however high its acceptance rates look.  The traversal-time distribution is the
    finer-grained companion -- a long tail says some crossings are far more expensive
    than the mean suggests.

    Input: :class:`~amberscope.artifacts.analysis.ScopeREMWalkerTrajectoryCSV`.
    Outputs: :class:`~amberscope.artifacts.analysis.ScopeREMRoundTripCSV` (per starting
    window) and :class:`~amberscope.artifacts.analysis.ScopeREMTraversalTimeCSV` (one
    row per completed traversal).  Two outputs rather than one: they are indexed
    differently -- per window and per traversal -- so merging them would mean padding
    one with blanks.

    Parameters
    ----------
    wnid : str
        Work node identifier.
    exchange_interval : float, default 1.0
        Time between exchange attempts.  At the default, traversal times are counted in
        exchange attempts rather than picoseconds.
    *args, **kwargs
        Forwarded to :class:`~amberstudio.worknodes.BaseSingleWorkNode`.
    """

    def __init__(self, wnid: str, *args, exchange_interval: float = 1.0, **kwargs) -> None:
        super().__init__(wnid=wnid, *args, **kwargs)
        self.exchange_interval = _validate_exchange_interval(self, exchange_interval)

    def _run(self, *, cwd: dirpath_t, sysname: str, binpath: Optional[filepath_t] = None, **kwargs) -> Any:
        del cwd, binpath, kwargs
        trips_csv = _output_path(self.work_dir, ScopeREMRoundTripCSV, sysname)
        times_csv = _output_path(self.work_dir, ScopeREMTraversalTimeCSV, sysname)
        if self.skippable and self._try_and_skip(sysname, trips_csv=trips_csv, times_csv=times_csv):
            return self.output_artifacts  # type: ignore[has-type]

        traj = self._trajectory()
        traversals = rem.traversals_by_window(traj)
        write_csv_rows(
            trips_csv,
            ["window", "traversals_count", "round_trips_count"],
            [[index + 1, int(traversals[index]), int(traversals[index] // 2)] for index in range(len(traversals))],
        )

        durations = rem.traversal_times(traj) * self.exchange_interval
        write_csv_rows(
            times_csv,
            ["traversal_index", "traversal_time_attempt"],
            [[index, f"{float(value):.6f}"] for index, value in enumerate(durations)],
        )
        if durations.size == 0:
            # Not an error: a ladder with a hard bottleneck completes no traversals, and
            # that *is* the finding. An empty table with a header says so; a missing file
            # would look like a crash.
            self.node_logger.warning(
                "No endpoint-to-endpoint traversals completed. The ladder may have a sealed boundary."
            )

        self.output_artifacts = self.fill_output_artifacts(sysname, trips_csv=trips_csv, times_csv=times_csv)
        return self.output_artifacts

    def _try_and_skip(self, sysname: str, *, trips_csv: Path, times_csv: Path) -> bool:
        try:
            self.output_artifacts = self.fill_output_artifacts(sysname, trips_csv=trips_csv, times_csv=times_csv)
        except (FileNotFoundError, ValueError) as exc:
            self.node_logger.debug(f"Can't skip {self.id}. Got: {exc}")
            return False
        self.node_logger.info(f"Skipped {self.id} WorkNode.")
        return True

    def fill_output_artifacts(self, sysname: str, *, trips_csv: Path, times_csv: Path) -> ArtifactContainer:
        """Wrap both the round-trip and traversal-time CSVs as declared outputs.

        Two artifacts, because the two tables are indexed differently.  Also writes the
        derived, off-graph manifest sidecar.

        Raises ``FileNotFoundError`` (via ``_require``) when an expected file is absent,
        which is how ``_try_and_skip`` decides a completed run cannot be reused.
        """
        artifacts: list[Any] = [
            ScopeREMRoundTripCSV(_require(trips_csv, self, trips_csv.name)),
            ScopeREMTraversalTimeCSV(_require(times_csv, self, times_csv.name)),
        ]
        container = ArtifactContainer(sysname, artifacts)
        write_manifest(self.work_dir, container, sysname=sysname, node_id=self.id)
        return container


@worknodehelper(
    file_exists=True,
    input_artifact_types=(ScopeREMWalkerTrajectoryCSV,),
    output_artifact_types=(ScopeREMConvergenceCSV,),
)
class ScopeREMConvergence(_REMNodeMixin, BaseSingleWorkNode):
    """Replica flow recomputed on contiguous blocks, as a stationarity check.

    Parameters
    ----------
    n_blocks : int, default 2
        Number of contiguous blocks.  Direction labels reset at each block boundary, so
        early exchanges in a block are unlabeled and more blocks means noisier profiles.
    exchange_interval : float, default 1.0
        Time between exchange attempts.
    """

    def __init__(self, wnid: str, *args, n_blocks: int = 2, exchange_interval: float = 1.0, **kwargs) -> None:
        super().__init__(wnid=wnid, *args, **kwargs)
        if n_blocks < 2:
            err_msg = f"n_blocks must be >= 2 for a convergence check. Got: {n_blocks}"
            _init_logger(self).error(err_msg)
            raise ValueError(err_msg)
        self.n_blocks = int(n_blocks)
        self.exchange_interval = _validate_exchange_interval(self, exchange_interval)

    def _run(self, *, cwd: dirpath_t, sysname: str, binpath: Optional[filepath_t] = None, **kwargs) -> Any:
        del cwd, binpath, kwargs
        out_csv = _output_path(self.work_dir, ScopeREMConvergenceCSV, sysname)
        if self.skippable and self._try_and_skip(sysname, out_csv=out_csv):
            return self.output_artifacts  # type: ignore[has-type]

        blocks = rem.block_replica_flow(
            self._trajectory(), n_blocks=self.n_blocks, exchange_interval=self.exchange_interval
        )
        rows = [
            [block_index, window + 1, _blank(block.f_up[window]), block.traversals, block.round_trips]
            for block_index, block in enumerate(blocks)
            for window in range(len(block.f_up))
        ]
        write_csv_rows(
            out_csv, ["block_index", "window", "f_up_fraction", "traversals_count", "round_trips_count"], rows
        )

        self.output_artifacts = self.fill_output_artifacts(sysname, out_csv=out_csv)
        return self.output_artifacts

    def _try_and_skip(self, sysname: str, *, out_csv: Path) -> bool:
        try:
            self.output_artifacts = self.fill_output_artifacts(sysname, out_csv=out_csv)
        except (FileNotFoundError, ValueError) as exc:
            self.node_logger.debug(f"Can't skip {self.id}. Got: {exc}")
            return False
        self.node_logger.info(f"Skipped {self.id} WorkNode.")
        return True

    def fill_output_artifacts(self, sysname: str, *, out_csv: Path) -> ArtifactContainer:
        """Wrap the per-block convergence CSV as this node's declared output.

        Also writes the derived, off-graph manifest sidecar.

        Raises ``FileNotFoundError`` (via ``_require``) when an expected file is absent,
        which is how ``_try_and_skip`` decides a completed run cannot be reused.
        """
        container = ArtifactContainer(sysname, [ScopeREMConvergenceCSV(_require(out_csv, self, out_csv.name))])
        write_manifest(self.work_dir, container, sysname=sysname, node_id=self.id)
        return container


@worknodehelper(
    file_exists=True,
    input_artifact_types=(ScopeREMWalkerTrajectoryCSV,),
    output_artifact_types=(ScopeREMWalkerDriftCSV,),
)
class ScopeREMWalkerDrift(_REMNodeMixin, BaseSingleWorkNode):
    """Per-``(walker, window)`` rate constants and their difference, the net drift.

    Splits each walker's hopping into an up-rate and a down-rate at every window and
    reports both plus their difference.  At equilibrium a walker has no preferred
    direction, so the drift should be consistent with zero everywhere; a systematic
    non-zero drift is the signature of a ladder that is still relaxing, or of a window
    whose Hamiltonian is misplaced relative to its neighbours.  Where
    :class:`ScopeREMReplicaFlow` aggregates over walkers, this keeps them separate --
    which is what lets one anomalous walker be told apart from a bad boundary.

    Input: :class:`~amberscope.artifacts.analysis.ScopeREMWalkerTrajectoryCSV`.
    Output: :class:`~amberscope.artifacts.analysis.ScopeREMWalkerDriftCSV`.

    Parameters
    ----------
    wnid : str
        Work node identifier.
    exchange_interval : float, default 1.0
        Time between exchange attempts; sets the units of the rate constants.
    *args, **kwargs
        Forwarded to :class:`~amberstudio.worknodes.BaseSingleWorkNode`.
    """

    def __init__(self, wnid: str, *args, exchange_interval: float = 1.0, **kwargs) -> None:
        super().__init__(wnid=wnid, *args, **kwargs)
        self.exchange_interval = _validate_exchange_interval(self, exchange_interval)

    def _run(self, *, cwd: dirpath_t, sysname: str, binpath: Optional[filepath_t] = None, **kwargs) -> Any:
        del cwd, binpath, kwargs
        out_csv = _output_path(self.work_dir, ScopeREMWalkerDriftCSV, sysname)
        if self.skippable and self._try_and_skip(sysname, out_csv=out_csv):
            return self.output_artifacts  # type: ignore[has-type]

        drift, k_up, k_down, residence = rem.walker_rate_constants(
            self._trajectory(), exchange_interval=self.exchange_interval
        )
        rows = [
            [
                walker + 1,
                window + 1,
                _blank(k_up[walker, window]),
                _blank(k_down[walker, window]),
                _blank(drift[walker, window]),
                int(residence[walker, window]),
            ]
            for walker in range(drift.shape[0])
            for window in range(drift.shape[1])
        ]
        write_csv_rows(
            out_csv,
            ["walker", "window", "k_up_per_attempt", "k_down_per_attempt", "drift_per_attempt", "residence_count"],
            rows,
        )

        self.output_artifacts = self.fill_output_artifacts(sysname, out_csv=out_csv)
        return self.output_artifacts

    def _try_and_skip(self, sysname: str, *, out_csv: Path) -> bool:
        try:
            self.output_artifacts = self.fill_output_artifacts(sysname, out_csv=out_csv)
        except (FileNotFoundError, ValueError) as exc:
            self.node_logger.debug(f"Can't skip {self.id}. Got: {exc}")
            return False
        self.node_logger.info(f"Skipped {self.id} WorkNode.")
        return True

    def fill_output_artifacts(self, sysname: str, *, out_csv: Path) -> ArtifactContainer:
        """Wrap the walker-drift CSV as this node's declared output.

        Also writes the derived, off-graph manifest sidecar.

        Raises ``FileNotFoundError`` (via ``_require``) when an expected file is absent,
        which is how ``_try_and_skip`` decides a completed run cannot be reused.
        """
        container = ArtifactContainer(sysname, [ScopeREMWalkerDriftCSV(_require(out_csv, self, out_csv.name))])
        write_manifest(self.work_dir, container, sysname=sysname, node_id=self.id)
        return container


# --------------------------------------------------------------------- terminal nodes


@worknodehelper(
    file_exists=True,
    input_artifact_types=(ScopeREMWalkerTrajectoryCSV, ScopeREMAcceptanceMatrixCSV),
    output_artifact_types=(ScopeREMSummaryJSON,),
)
class ScopeREMSummary(_REMNodeMixin, BaseSingleWorkNode):
    """Headline replica-exchange metrics as one JSON document.

    The one-glance verdict on a ladder: window count, exchange count, mean acceptance,
    round-trip totals and the replica-flow bottleneck, reduced to a handful of scalars.
    It exists so a campaign sweep can compare hundreds of runs without opening ten CSVs
    per run -- the tables stay authoritative, this is the index into them.

    Input: :class:`~amberscope.artifacts.analysis.ScopeREMWalkerTrajectoryCSV`.
    Output: :class:`~amberscope.artifacts.analysis.ScopeREMSummaryJSON`.

    Parameters
    ----------
    wnid : str
        Work node identifier.
    exchange_interval : float, default 1.0
        Time between exchange attempts; sets the units of every rate in the document.
    *args, **kwargs
        Forwarded to :class:`~amberstudio.worknodes.BaseSingleWorkNode`.

    Notes
    -----
    ``nan``/``inf`` are serialized as JSON ``null`` by ``_json_safe``, because a bare
    ``NaN`` token is not valid JSON and would make the document unreadable to a strict
    parser rather than merely incomplete.
    """

    def __init__(self, wnid: str, *args, exchange_interval: float = 1.0, **kwargs) -> None:
        super().__init__(wnid=wnid, *args, **kwargs)
        self.exchange_interval = _validate_exchange_interval(self, exchange_interval)

    def _run(self, *, cwd: dirpath_t, sysname: str, binpath: Optional[filepath_t] = None, **kwargs) -> Any:
        del cwd, binpath, kwargs
        out_json = _output_path(self.work_dir, ScopeREMSummaryJSON, sysname)
        if self.skippable and self._try_and_skip(sysname, out_json=out_json):
            return self.output_artifacts  # type: ignore[has-type]

        traj = self._trajectory()
        accept = self._acceptance()
        _, _, marginal = rem.exchange_probability_by_walker(traj, accept)
        flux = rem.exchange_flux(traj, exchange_interval=self.exchange_interval, warn=self._warn)
        flow = rem.replica_flow(traj, exchange_interval=self.exchange_interval)
        durations = rem.traversal_times(traj)
        bottleneck = _bottleneck_boundary(flow)

        summary = {
            "n_windows": rem.n_windows(traj),
            "n_exchanges": int(traj.shape[0] - 1),
            "exchange_interval": self.exchange_interval,
            "acceptance": {
                "mean": float(np.nanmean(accept)),
                "per_window_marginal": marginal,
            },
            "traversals": flow.traversals,
            "traversal_rate": flow.traversal_rate,
            "round_trip_definition": ROUND_TRIP_DEFINITION,
            "round_trips": flow.round_trips,
            "round_trip_rate": flow.round_trip_rate,
            "traversal_time": {
                "count": int(durations.size),
                "mean": float(np.mean(durations)) if durations.size else None,
                "median": float(np.median(durations)) if durations.size else None,
            },
            "replica_flow": {
                "labeled_fraction": flow.labeled_fraction,
                "mean_up_current": flow.mean_current,
                "bottleneck_boundary": [bottleneck, bottleneck + 1] if bottleneck is not None else None,
                "f_up": flow.f_up,
                "optimal_density": flow.optimal_density,
            },
            "rate_constants": {"k_up": flux.k_up, "k_down": flux.k_down},
        }
        out_json.parent.mkdir(parents=True, exist_ok=True)
        out_json.write_text(json.dumps(_json_safe(summary), indent=2), encoding="utf-8")

        self.output_artifacts = self.fill_output_artifacts(sysname, out_json=out_json)
        return self.output_artifacts

    def _try_and_skip(self, sysname: str, *, out_json: Path) -> bool:
        try:
            self.output_artifacts = self.fill_output_artifacts(sysname, out_json=out_json)
        except (FileNotFoundError, ValueError) as exc:
            self.node_logger.debug(f"Can't skip {self.id}. Got: {exc}")
            return False
        self.node_logger.info(f"Skipped {self.id} WorkNode.")
        return True

    def fill_output_artifacts(self, sysname: str, *, out_json: Path) -> ArtifactContainer:
        """Wrap the summary JSON as this node's declared output.

        Also writes the derived, off-graph manifest sidecar.

        Raises ``FileNotFoundError`` (via ``_require``) when an expected file is absent,
        which is how ``_try_and_skip`` decides a completed run cannot be reused.
        """
        container = ArtifactContainer(sysname, [ScopeREMSummaryJSON(_require(out_json, self, out_json.name))])
        write_manifest(self.work_dir, container, sysname=sysname, node_id=self.id)
        return container


#: Written into the summary JSON so a file states which definition its round-trip numbers use.
ROUND_TRIP_DEFINITION = "there-and-back: one round trip is two end-to-end traversals by the same walker"


def _bottleneck_boundary(flow: Any) -> Optional[int]:
    """Lower window of the boundary with the steepest fall in the up-moving fraction.

    Boundaries whose fall is undefined (a window no labelled walker visited) are ignored;
    ``None`` when there is no boundary with a defined fall.
    """
    drops = np.asarray(flow.f_drop, dtype=float)
    if drops.size == 0 or np.all(np.isnan(drops)):
        return None
    return int(flow.boundaries[int(np.nanargmax(drops))])


def _json_safe(value: Any) -> Any:
    """Convert numpy scalars/arrays to plain Python, and ``nan``/``inf`` to ``None``.

    ``json.dumps`` would happily emit the bare token ``NaN``, which is not JSON and which
    a strict reader rejects.  ``null`` is the honest encoding of "undefined here" -- rate
    constants at the ends of the ladder produce these by construction.
    """
    if isinstance(value, (np.floating, float)):
        number = float(value)
        return None if math.isnan(number) or math.isinf(number) else number
    if isinstance(value, (np.integer, int)):
        return int(value)
    if isinstance(value, np.ndarray):
        return [_json_safe(item) for item in value.tolist()]
    if isinstance(value, dict):
        return {key: _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(item) for item in value]
    return value


@worknodehelper(
    file_exists=True,
    input_artifact_types=REPORT_INPUT_TYPES,
    output_artifact_types=(ScopeREMReportHTML,),
    enforce_output_types=False,
    # Same reasoning as `AnalysisHTMLReport`: each card degrades to a placeholder on its
    # own, and `_run` still raises when nothing usable arrives, so demanding all nine
    # inputs buys no safety while making the node unrunnable on any partial graph.
    need_all_input_artifacts=False,
)
class ScopeREMReport(BaseSingleWorkNode):
    """Render one self-contained plotly dashboard of the replica-exchange diagnostics.

    Per *target*, not per ``(target, window)``.  A remlog describes one whole
    ``LambdaMDRun``, so unlike ``AnalysisHTMLReport`` there is nothing window-specific to
    separate -- which is also why this is a separate node rather than extra cards on that
    report, whose per-window instances would each receive the same REM artifact.
    """

    takes_multiple_artifacts = True
    takes_multiple_nodes = True

    def __init__(self, wnid: str, *args, label: Optional[str] = None, **kwargs) -> None:
        super().__init__(wnid=wnid, *args, **kwargs)
        if label is not None and ("/" in label or "\\" in label):
            err_msg = f"label must be filename-safe (no path separators). Got: {label!r}"
            _init_logger(self).error(err_msg)
            raise ValueError(err_msg)
        self.label = label

    def _run(self, *, cwd: dirpath_t, sysname: str, binpath: Optional[filepath_t] = None, **kwargs) -> Any:
        del cwd, binpath, kwargs
        out_html = _output_path(
            self.work_dir, ScopeREMReportHTML, sysname if not self.label else f"{sysname}_{self.label}"
        )
        if self.skippable and self._try_and_skip(sysname, out_html=out_html):
            return self.output_artifacts  # type: ignore[has-type]

        sections: list[str] = []
        bundle = plot.PlotlyBundle(plot.BUNDLE_CDN)
        for artifact_type in REPORT_INPUT_TYPES:
            path = _optional_input(self.input_artifacts, artifact_type.__name__)
            if path is None:
                continue
            figures = plot.for_artifact(path)
            if figures is None:
                continue
            for figure in figures if isinstance(figures, list) else [figures]:
                sections.append(plot.figure_html(figure, bundle))

        if not sections:
            err_msg = f"{self.__class__.__name__} received no plottable replica-exchange output."
            self.node_logger.error(err_msg)
            raise ValueError(err_msg)

        title = f"Replica-exchange diagnostics: {sysname}"
        out_html.parent.mkdir(parents=True, exist_ok=True)
        out_html.write_text(
            "<!doctype html>\n<html><head><meta charset='utf-8'>"
            f"<title>{title}</title></head><body>\n<h1>{title}</h1>\n" + "\n".join(sections) + "\n</body></html>\n",
            encoding="utf-8",
        )

        self.output_artifacts = self.fill_output_artifacts(sysname, out_html=out_html)
        return self.output_artifacts

    def _try_and_skip(self, sysname: str, *, out_html: Path) -> bool:
        try:
            self.output_artifacts = self.fill_output_artifacts(sysname, out_html=out_html)
        except (FileNotFoundError, ValueError) as exc:
            self.node_logger.debug(f"Can't skip {self.id}. Got: {exc}")
            return False
        self.node_logger.info(f"Skipped {self.id} WorkNode.")
        return True

    def fill_output_artifacts(self, sysname: str, *, out_html: Path) -> ArtifactContainer:
        """Wrap the rendered dashboard HTML as this node's declared output.

        Also writes the derived, off-graph manifest sidecar.

        Raises ``FileNotFoundError`` (via ``_require``) when an expected file is absent,
        which is how ``_try_and_skip`` decides a completed run cannot be reused.
        """
        container = ArtifactContainer(sysname, [ScopeREMReportHTML(_require(out_html, self, out_html.name))])
        write_manifest(self.work_dir, container, sysname=sysname, node_id=self.id)
        return container


def _optional_input(input_artifacts: ArtifactContainer, artifact_name: str) -> Optional[Path]:
    """Return an input artifact's path, or ``None`` when it did not arrive."""
    try:
        return Path(input_artifacts[artifact_name])
    except (KeyError, TypeError):
        return None
