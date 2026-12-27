"""Walker-diffusion numerics for a single replica-exchange (REMD) exchange log.

Vendored from `REMAnalysis <https://github.com/piskuliche/REMAnalysis>`_ at commit
``d677436eed9b5aa14b4d7c256c4b5cc54877dbc3`` (2026-06-26), combining that package's
``remanalysis/parsing.py`` and ``remanalysis/analysis.py``.  Vendored rather than
depended on because ``remanalysis`` is not published to PyPI, and amberscope
publishes to a private registry that cannot resolve a VCS pin.

**Re-syncing is a manual step.**  There is no automation watching upstream.  When
upstream changes, diff it against this module by hand and update the commit named
above.

Four deliberate divergences from upstream, all noted at their call sites:

1. :func:`read_log_text` decompresses ``.tar.zst`` with :mod:`zstandard` rather than
   shelling out to ``tar --use-compress-program=unzstd``.  amberscope already hard-imports
   ``zstandard`` in :mod:`amberscope.flows.trajectoryanalysis`, so this removes a
   dependency on an external ``tar`` built with zstd support.
2. :func:`exchange_flux` takes a ``warn`` callback instead of calling :func:`print`, so a
   work node can route its consistency check to ``node.log``.  The core keeps no logging
   dependency of its own.
3. :func:`roundtrip_count` counts there-and-back round trips.  Upstream's function of that
   name counts one-way end-to-end traversals, which is :func:`traversal_count` here.
4. :func:`replica_flow` leaves ``diffusivity`` and ``optimal_density`` undefined (``nan``)
   at a boundary where the up-moving fraction does not fall, instead of clipping the
   drop to a tiny positive number and normalizing by the resulting outlier.

Everything here is a pure function of its inputs -- no filesystem writes, no logging, no
work node imports -- which is what keeps it unit-testable on synthetic logs.

The central object is a **walker-position trajectory**: an ``(n_exchanges + 1, n_windows)``
integer array whose entry ``[t, w]`` is the 1-based window occupied at exchange ``t`` by
the walker that started in window ``w + 1``.  Every analysis below takes one.

Note that this axis is the *exchange attempt*, not the MD frame.  Outputs derived from it
are therefore ``ROW_SCOPE_REDUCTION`` and never enter
:class:`~amberscope.worknodes.trialcollect.ScopeTrialCollector`, whose frame axis comes
from frame-dense MD sources.

Examples
--------
>>> from amberscope.analysis import rem
>>> traj, accept = rem.parse_log_with_acceptance("remd_sysA.log")   # doctest: +SKIP
>>> flow = rem.replica_flow(traj)                                   # doctest: +SKIP
>>> flow.round_trips                                                # doctest: +SKIP
17
"""

from __future__ import annotations

import io
import re
import tarfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

import numpy as np
import zstandard

from amberstudio.primitives import filepath_t

__all__ = (
    # -- parsing
    "PAT_EXCHANGE",
    "PAT_ROW",
    "MAX_DECOMPRESSED_BYTES",
    "read_log_text",
    "parse_exchanges",
    "build_trajectory",
    "build_acceptance",
    "parse_log",
    "parse_log_with_acceptance",
    # -- results
    "FluxResult",
    "ReplicaFlow",
    # -- analyses
    "n_windows",
    "sample_windows",
    "msd",
    "roundtrip_count",
    "roundtrips_by_window",
    "traversal_count",
    "traversals_by_window",
    "roundtrip_event_times",
    "traversal_times",
    "cumulative_round_trips",
    "block_replica_flow",
    "occupancy_probabilities",
    "native_profile",
    "exchange_probability_by_walker",
    "exchange_flux",
    "direction_labels",
    "replica_flow",
    "walker_rate_constants",
    "conditioned_profile_after_hit",
)

#: A line that starts a new exchange block, e.g. ``"# exchange 42"``.
PAT_EXCHANGE = re.compile(r"^# exchange\s+(\d+)")

#: A per-replica row.  Columns are, in order::
#:
#:     replica  neighbor  Temp0  PotE(x_1)  PotE(x_2)  left_fe  right_fe  Success  rate
#:
#: Amber writes these fixed-width, so adjacent numeric columns can run together
#: (e.g. ``"298.00-129690.32"``) and the free-energy columns may read ``"-Infinity"``.
#: Only the replica, neighbor and success flag are needed, so this matches the two leading
#: integers and the standalone ``T``/``F`` preceding the trailing success rate, and skips
#: whatever lies between.  This also matches rows written by amberstudio's own
#: ``openmm.worknodes.io_amber.format_remlog_row``.
PAT_ROW = re.compile(r"^\s*(\d+)\s+(-?\d+)\b.*\s([TF])\s+[-0-9.]+\s*$")

#: Ceiling on a single decompressed remlog, so an operator-supplied archive cannot
#: exhaust memory on a shared compute host. 2 GiB is far past any real remlog.
MAX_DECOMPRESSED_BYTES = 2 * 1024**3

#: One ``(replica, neighbor, success)`` row of an exchange block.
_ExchangeRow = tuple[int, int, bool]

#: Callback used to surface a consistency warning without importing a logger.
WarnCallback = Callable[[str], None]


@dataclass
class FluxResult:
    """Walker flux and nearest-neighbor exchange rate constants.

    Rates and fluxes are expressed per ``exchange_interval`` (per exchange attempt when the
    interval is ``1.0``).  Per-window arrays are indexed ``[window - 1]``; per-boundary
    arrays are indexed by :attr:`boundaries`.
    """

    boundaries: np.ndarray  #: lower window index ``i`` of each boundary ``(i, i+1)``
    up_crossings: np.ndarray  #: total ``i -> i+1`` transitions per boundary
    down_crossings: np.ndarray  #: total ``i+1 -> i`` transitions per boundary
    net_flux: np.ndarray  #: ``(up - down) / total_time`` per boundary
    gross_flux: np.ndarray  #: ``(up + down) / total_time`` per boundary
    residence: np.ndarray  #: frames spent in each window (summed over walkers)
    k_up: np.ndarray  #: rate ``i -> i+1`` per window (``nan`` at the top window)
    k_down: np.ndarray  #: rate ``i -> i-1`` per window (``nan`` at the bottom window)
    total_time: float  #: ``n_steps * exchange_interval``
    exchange_interval: float  #: time between exchange attempts


@dataclass
class ReplicaFlow:
    """Trebst-Troyer replica-flow (feedback-optimized parallel tempering).

    Walkers are labeled by the last endpoint they touched (``up`` after the bottom window,
    ``down`` after the top).  :attr:`f_up` is the steady-state fraction of up-movers per
    window and should decrease monotonically from 1 to 0; a steep local drop marks a
    diffusion bottleneck.  Because exactly one walker occupies each window at every step,
    occupancy is uniform, so the local diffusivity reduces to ``D ~ 1/(f_up[i] - f_up[i+1])``
    and the optimal window density to ``~ sqrt(f_up[i] - f_up[i+1])``.
    """

    f_up: np.ndarray  #: fraction of up-moving occupancy per window
    n_up: np.ndarray  #: up-labeled frames per window
    n_down: np.ndarray  #: down-labeled frames per window
    labeled_fraction: float  #: fraction of frames that carried a direction label
    boundaries: np.ndarray  #: lower window index ``i`` of each boundary ``(i, i+1)``
    f_drop: np.ndarray  #: ``f_up[i] - f_up[i+1]`` per boundary
    up_current: np.ndarray  #: net up-labeled current per boundary, per unit time
    mean_current: float  #: :attr:`up_current` averaged over boundaries
    diffusivity: np.ndarray  #: relative ``D ~ 1/f_drop`` per boundary (mean 1; ``nan`` where ``f_drop <= 0``)
    optimal_density: np.ndarray  #: suggested relative window density (mean 1; ``nan`` where ``f_drop <= 0``)
    traversals: int  #: one-way end-to-end traversals, summed over walkers
    traversal_rate: float  #: traversals per unit time
    round_trips: int  #: there-and-back round trips, summed over walkers
    round_trip_rate: float  #: round trips per unit time
    total_time: float  #: ``n_steps * exchange_interval``
    exchange_interval: float  #: time between exchange attempts


# ---------------------------------------------------------------------------------------
# Parsing
# ---------------------------------------------------------------------------------------


def _decompress_zst(path: Path, *, max_output_bytes: int = MAX_DECOMPRESSED_BYTES) -> bytes:
    """Return the decompressed bytes of a zstd-compressed file, bounded.

    The bound matters because a remlog is an operator-supplied artifact on a shared compute
    host: an unbounded ``read()`` on a hostile or merely pathological archive is an
    availability problem for every other job on the node.
    """
    with path.open("rb") as handle:
        reader = zstandard.ZstdDecompressor().stream_reader(handle)
        payload = reader.read(max_output_bytes + 1)
    if len(payload) > max_output_bytes:
        raise ValueError(
            f"'{path.name}' decompresses to more than {max_output_bytes} bytes; "
            "refusing to buffer it. Raise `max_output_bytes` if this log is genuinely that large."
        )
    return payload


def _is_log_member(name: str) -> bool:
    """Whether a tar member looks like a remlog rather than something bundled beside it."""
    stem = Path(name).name
    return ".log" in stem and not stem.startswith(".")


def read_log_text(path: filepath_t, *, member_filter: Optional[Callable[[str], bool]] = None) -> str:
    """Return the text of a remlog, transparently decompressing ``.zst`` and ``.tar.zst``.

    A plain log file is read directly.  A ``.tar.zst`` archive is decompressed and its
    **log-like** members are concatenated in **name order**, separated by newlines.

    Upstream piped the archive through ``tar -xOf``, which concatenates every member in
    archive order.  Three deliberate divergences, because vendoring is the opportunity to
    fix them (ATTMOS/amberscope#17 review):

    * **Members are filtered.**  A bundle that also carries an ``mdout``, a second system's
      log or a ``nohup`` capture would otherwise feed those lines to
      :func:`parse_exchanges`, and any line matching :data:`PAT_ROW` -- two leading integers
      and a trailing ``T``/``F`` plus a float is not an implausible shape for an Amber
      table -- would be appended to whichever exchange block happened to be open.
    * **Members are sorted by name**, not left in archive order, so a multi-segment bundle
      replays deterministically rather than in whatever order the packer chose.
    * **Members are joined with a newline.**  A truncated member may lack a trailing
      newline, and a bare ``"".join`` would fuse its last line onto the next member's first,
      hiding a ``# exchange`` marker.

    Parameters
    ----------
    path : filepath_t
        Path to a ``.log``, ``.log.zst`` or ``.log.tar.zst`` file.
    member_filter : Callable[[str], bool], optional
        Predicate on the member name, for archives whose logs are named unusually.  Defaults
        to "the name contains ``.log``".

    Returns
    -------
    str
        The log text.  Undecodable bytes are ignored rather than raising, because a
        truncated log from an interrupted run is still worth analyzing.

    Raises
    ------
    ValueError
        If the archive decompresses past the size bound, or contains no log-like member.
    """
    file_path = Path(path)
    keep = member_filter if member_filter is not None else _is_log_member
    if file_path.name.endswith(".tar.zst"):
        payload = _decompress_zst(file_path)
        chunks: list[str] = []
        with tarfile.open(fileobj=io.BytesIO(payload), mode="r:") as archive:
            members = sorted(
                (m for m in archive.getmembers() if m.isfile() and keep(m.name)),
                key=lambda m: m.name,
            )
            if not members:
                raise ValueError(
                    f"'{file_path.name}' contains no log-like member. "
                    "Pass `member_filter=` if the remlog is named unusually."
                )
            for member in members:
                extracted = archive.extractfile(member)
                if extracted is None:
                    continue
                chunks.append(extracted.read().decode("utf-8", errors="ignore"))
        return "\n".join(chunks)
    if file_path.suffix == ".zst":
        return _decompress_zst(file_path).decode("utf-8", errors="ignore")
    return file_path.read_text(errors="ignore")


def parse_exchanges(text: str) -> list[list[_ExchangeRow]]:
    """Split raw log text into a list of exchange blocks.

    Each block is a list of ``(replica, neighbor, success)`` tuples.
    """
    exchanges: list[list[_ExchangeRow]] = []
    current: Optional[list[_ExchangeRow]] = None
    for line in text.splitlines():
        if PAT_EXCHANGE.match(line):
            if current is not None:
                exchanges.append(current)
            current = []
            continue
        row = PAT_ROW.match(line)
        if row and current is not None:
            current.append((int(row.group(1)), int(row.group(2)), row.group(3) == "T"))
    if current is not None:
        exchanges.append(current)
    return exchanges


def _window_count(exchanges: list[list[_ExchangeRow]]) -> int:
    """Infer the ladder size from the highest replica index seen.

    Raises a domain-specific error when blocks exist but none of their rows parsed, which
    is exactly what happens if Amber changes its row format and :data:`PAT_ROW` stops
    matching while :data:`PAT_EXCHANGE` still does.  That is the most likely real-world
    failure of this module, and bare ``max() arg is an empty sequence`` names none of it.
    """
    replicas = [rep for block in exchanges for rep, _, _ in block]
    if not replicas:
        raise ValueError(
            "exchange blocks contain no parseable replica rows; PAT_ROW may not match this "
            "remlog dialect (Amber's row format may have changed)"
        )
    return max(replicas)


def build_trajectory(exchanges: list[list[_ExchangeRow]]) -> np.ndarray:
    """Replay accepted swaps to produce a walker-position trajectory.

    Returns an ``(n_exchanges + 1, n_windows)`` integer array where entry ``[t, w]`` is the
    1-based window index occupied at time ``t`` by the walker that started in window
    ``w + 1``.

    Each block is walked in one direction only: a row whose neighbor is ``-1`` made no
    attempt, and a row with ``rep > neigh`` is the mirror of one already seen, so applying
    both would swap the pair twice and undo it.
    """
    if not exchanges:
        raise ValueError("no exchange blocks found in log")

    window_count = _window_count(exchanges)
    walker_at_pos = list(range(1, window_count + 1))
    pos_of_walker = list(range(1, window_count + 1))
    traj = np.zeros((len(exchanges) + 1, window_count), dtype=int)
    traj[0] = np.arange(1, window_count + 1)

    for t, block in enumerate(exchanges, start=1):
        for rep, neigh, success in block:
            if neigh == -1 or rep > neigh:
                continue
            if success:
                wi = walker_at_pos[rep - 1]
                wj = walker_at_pos[neigh - 1]
                walker_at_pos[rep - 1], walker_at_pos[neigh - 1] = wj, wi
                pos_of_walker[wi - 1], pos_of_walker[wj - 1] = neigh, rep
        traj[t] = np.array(pos_of_walker)
    return traj


def build_acceptance(exchanges: list[list[_ExchangeRow]]) -> np.ndarray:
    """Per-window exchange-attempt outcomes, one row per exchange block.

    Returns an ``(n_exchanges, n_windows)`` float array where entry ``[i, w]`` is
    ``1.0``/``0.0`` for an accepted/rejected attempt at window ``w + 1`` in block ``i``, and
    ``nan`` when that window made no attempt (neighbor ``-1``).  Row ``i`` aligns with the
    **pre-swap** occupancy ``trajectory[i]``.

    .. warning::
       **This array is indexed by WINDOW.  The trajectory is indexed by WALKER.**  The two
       have the same shape and different column meaning, which is the single easiest way to
       produce a plausible-looking but wrong acceptance number (ATTMOS/amberscope#17
       review).  To ask "did *walker* ``k`` succeed at time ``t``", the window that walker
       occupied must be looked up first::

           accept[t, trajectory[t, k] - 1]     # correct
           accept[t, k]                        # WRONG unless t == 0

       At ``t == 0`` the walker permutation is the identity, so the two agree and a test
       that only checks the first step cannot tell them apart.
       :func:`exchange_probability_by_walker` does this translation via its ``walker_at``
       table; anything else consuming ``accept`` must do the same.
    """
    if not exchanges:
        raise ValueError("no exchange blocks found in log")

    window_count = _window_count(exchanges)
    accept = np.full((len(exchanges), window_count), np.nan)
    for i, block in enumerate(exchanges):
        for rep, neigh, success in block:
            if neigh != -1:
                accept[i, rep - 1] = 1.0 if success else 0.0
    return accept


def parse_log(path: filepath_t) -> np.ndarray:
    """Parse a single remlog file into a walker-position trajectory."""
    return build_trajectory(parse_exchanges(read_log_text(path)))


def parse_log_with_acceptance(path: filepath_t) -> tuple[np.ndarray, np.ndarray]:
    """Parse a remlog into ``(trajectory, acceptance)``.

    ``trajectory`` has shape ``(n_exchanges + 1, n_windows)`` and ``acceptance`` has shape
    ``(n_exchanges, n_windows)``; ``acceptance[i]`` is aligned with the pre-swap occupancy
    ``trajectory[i]``.

    **The two arrays use different column conventions**: the trajectory is keyed by
    *walker*, the acceptance by *window*.  See :func:`build_acceptance` for why that matters
    and how to translate between them.
    """
    exchanges = parse_exchanges(read_log_text(path))
    return build_trajectory(exchanges), build_acceptance(exchanges)


# ---------------------------------------------------------------------------------------
# Analyses
# ---------------------------------------------------------------------------------------


def n_windows(traj: np.ndarray) -> int:
    """Return the number of windows in a walker trajectory."""
    return int(traj.shape[1])


def sample_windows(traj: np.ndarray, n: int = 5) -> list[int]:
    """Pick up to ``n`` representative starting windows spanning the range."""
    nw = n_windows(traj)
    if nw <= n:
        return list(range(1, nw + 1))
    return sorted({int(w) for w in np.linspace(1, nw, n)})


def msd(traj: np.ndarray) -> np.ndarray:
    """Squared displacement from the starting window, per window over time.

    Returns an ``(n_windows, n_steps + 1)`` array.
    """
    starts = np.arange(1, n_windows(traj) + 1)[None, :]
    disp = traj - starts
    return (disp.T) ** 2


def traversal_count(pos: np.ndarray, total_windows: int) -> int:
    """Count one-way end-to-end traversals (window 1 to the last window, or back) for one walker.

    A traversal is complete when the walker touches one end of the ladder having last
    touched the other.  A walker that has only ever touched one end has made none.
    """
    state = "mid"
    count = 0
    for p in pos:
        if state in ("mid", "high") and p == 1:
            if state == "high":
                count += 1
            state = "low"
        elif state in ("mid", "low") and p == total_windows:
            if state == "low":
                count += 1
            state = "high"
    return count


def roundtrip_count(pos: np.ndarray, total_windows: int) -> int:
    """Count there-and-back round trips for one walker: two traversals make one.

    Upstream REMAnalysis gives this name to the traversal count; see :func:`traversal_count`.
    """
    return traversal_count(pos, total_windows) // 2


def traversals_by_window(traj: np.ndarray) -> np.ndarray:
    """One-way traversal count for each starting window."""
    nw = n_windows(traj)
    return np.array([traversal_count(traj[:, w], nw) for w in range(nw)])


def roundtrips_by_window(traj: np.ndarray) -> np.ndarray:
    """Round-trip count for each starting window."""
    return traversals_by_window(traj) // 2


def roundtrip_event_times(pos: np.ndarray, total_windows: int) -> list[int]:
    """Times at which a walker completes an endpoint-to-endpoint traversal.

    Each returned time marks reaching one endpoint after last touching the other (the events
    counted by :func:`traversal_count`).  Gaps between consecutive events are traversal
    times; a full round trip spans two of them.
    """
    state = "mid"
    times: list[int] = []
    for t, p in enumerate(pos):
        if state in ("mid", "high") and p == 1:
            if state == "high":
                times.append(t)
            state = "low"
        elif state in ("mid", "low") and p == total_windows:
            if state == "low":
                times.append(t)
            state = "high"
    return times


def traversal_times(traj: np.ndarray) -> np.ndarray:
    """Endpoint-to-endpoint traversal durations pooled over all walkers.

    A duration runs from the arrival at one end to the arrival at the other, so it includes
    the time the walker lingered near the end it started from.  A walker's first traversal
    has no earlier arrival to count from and contributes no duration, so there are fewer
    durations than traversals: one fewer for each walker that completed any.
    """
    nw = n_windows(traj)
    durations: list[int] = []
    for k in range(nw):
        events = roundtrip_event_times(traj[:, k], nw)
        durations.extend(np.diff(events).tolist())
    return np.asarray(durations, dtype=float)


def cumulative_round_trips(traj: np.ndarray) -> np.ndarray:
    """Sorted traversal-completion times pooled over walkers.

    The cumulative traversal count over time is ``arange(1, len + 1)`` against these times;
    a roughly constant slope indicates steady-state flow.
    """
    nw = n_windows(traj)
    times: list[int] = []
    for k in range(nw):
        times.extend(roundtrip_event_times(traj[:, k], nw))
    return np.sort(np.asarray(times, dtype=int))


def block_replica_flow(traj: np.ndarray, n_blocks: int = 2, exchange_interval: float = 1.0) -> list[ReplicaFlow]:
    """Replica-flow analysis on contiguous trajectory blocks.

    Comparing :attr:`~ReplicaFlow.f_up` and round-trip rate across blocks is a stationarity
    check: overlapping curves indicate the run is converged.  Direction labels reset at each
    block boundary, so early frames in a block are unlabeled.
    """
    return [
        replica_flow(block, exchange_interval=exchange_interval) for block in np.array_split(traj, n_blocks, axis=0)
    ]


def occupancy_probabilities(traj: np.ndarray) -> np.ndarray:
    """Window-occupancy distribution for each starting window.

    Returns an ``(n_windows, n_windows)`` array; row ``s`` is the probability of the walker
    that started in window ``s + 1`` being in each window.
    """
    nw = n_windows(traj)
    probs = np.zeros((nw, nw), dtype=float)
    for start in range(nw):
        probs[start] = np.bincount(traj[:, start] - 1, minlength=nw)
    probs /= traj.shape[0]
    return probs


def native_profile(traj: np.ndarray, start_window: int) -> np.ndarray:
    """Occupancy distribution for a walker that starts in ``start_window``."""
    nw = n_windows(traj)
    counts = np.bincount(traj[:, start_window - 1] - 1, minlength=nw).astype(float)
    return counts / counts.sum()


def exchange_probability_by_walker(traj: np.ndarray, accept: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Conditional exchange-acceptance per ``(walker, window)``.

    For every exchange, each walker occupies one window and makes at most one attempt; its
    outcome is credited to ``(walker, window)``.  Marginalizing over time gives
    ``P(accept | walker, window)``.

    Parameters
    ----------
    traj : np.ndarray
        Trajectory of shape ``(n_exchanges + 1, n_windows)``.
    accept : np.ndarray
        Acceptance array of shape ``(n_exchanges, n_windows)`` aligned with the pre-swap
        occupancy ``traj[:-1]`` (see :func:`build_acceptance`).

    Returns
    -------
    prob : np.ndarray
        ``(n_walkers, n_windows)`` acceptance probability; ``nan`` where a walker made no
        attempts in that window.  Row ``k`` is the walker that started in window ``k + 1``.
    attempts : np.ndarray
        ``(n_walkers, n_windows)`` count of attempts behind each ``prob`` cell.
    marginal : np.ndarray
        ``(n_windows,)`` window acceptance ``P(accept | window)`` pooled over walkers
        (independent of identity).

    Raises
    ------
    ValueError
        If ``accept`` does not align with ``traj[:-1]``.
    """
    nw = n_windows(traj)
    traj_pre = traj[:-1]
    n_steps = traj_pre.shape[0]
    if accept.shape != (n_steps, nw):
        raise ValueError(f"accept shape {accept.shape} does not match trajectory {(n_steps, nw)}")

    # walker_at[t, w] = index of the walker occupying window w+1 at time t.
    walker_at = np.empty_like(traj_pre)
    rows = np.arange(n_steps)[:, None]
    walker_at[rows, traj_pre - 1] = np.arange(nw)[None, :]

    mask = ~np.isnan(accept)
    t_idx, w_idx = np.where(mask)
    walker_idx = walker_at[t_idx, w_idx]

    attempts = np.zeros((nw, nw))
    accepted = np.zeros((nw, nw))
    np.add.at(attempts, (walker_idx, w_idx), 1.0)
    np.add.at(accepted, (walker_idx, w_idx), accept[t_idx, w_idx])

    with np.errstate(invalid="ignore", divide="ignore"):
        prob = np.where(attempts > 0, accepted / attempts, np.nan)
        col_attempts = attempts.sum(axis=0)
        marginal = np.where(col_attempts > 0, accepted.sum(axis=0) / col_attempts, np.nan)
    return prob, attempts, marginal


def exchange_flux(
    traj: np.ndarray,
    exchange_interval: float = 1.0,
    *,
    warn: Optional[WarnCallback] = None,
) -> FluxResult:
    """Walker flux and exchange rate constants across the lambda ladder.

    Each accepted swap moves a walker by one window, so transitions are nearest-neighbor.
    Counting ``i -> i+1`` and ``i+1 -> i`` moves and the time each window is occupied yields
    the boundary fluxes and the per-window first-order rate constants
    ``k = transitions / residence``.

    Parameters
    ----------
    traj : np.ndarray
        Trajectory of shape ``(n_steps + 1, n_windows)``.
    exchange_interval : float, default 1.0
        Time between exchange attempts.  Leave at ``1.0`` to report rates per attempt, or
        pass the physical interval (e.g. ps) for physical rates.
    warn : Callable[[str], None], optional
        Called with a message if multi-window jumps are detected, which cannot happen in a
        well-formed log and means transitions are being miscounted.  Upstream printed to
        stdout; taking a callback lets a work node route this to ``node.log`` without the
        core importing a logger.

    Returns
    -------
    FluxResult
    """
    nw = n_windows(traj)
    steps = np.diff(traj, axis=0)
    origins = traj[:-1]
    n_steps = origins.shape[0]

    jumps = int(np.sum(np.abs(steps) > 1))
    if jumps and warn is not None:
        warn(f"{jumps} multi-window jumps ignored in flux counting")

    up_from = np.bincount(origins[steps == 1] - 1, minlength=nw).astype(float)
    down_from = np.bincount(origins[steps == -1] - 1, minlength=nw).astype(float)
    residence = np.bincount(origins.ravel() - 1, minlength=nw).astype(float)
    total_time = n_steps * exchange_interval

    boundaries = np.arange(1, nw)  # boundary i sits between windows i and i+1
    up_crossings = up_from[:-1]  # i -> i+1, for i = 1 .. nw-1
    down_crossings = down_from[1:]  # i+1 -> i, for i = 1 .. nw-1
    net_flux = (up_crossings - down_crossings) / total_time
    gross_flux = (up_crossings + down_crossings) / total_time

    with np.errstate(invalid="ignore", divide="ignore"):
        k_up = np.where(residence > 0, up_from / residence / exchange_interval, np.nan)
        k_down = np.where(residence > 0, down_from / residence / exchange_interval, np.nan)
    k_up[-1] = np.nan  # no upward boundary above the top window
    k_down[0] = np.nan  # no downward boundary below the bottom window

    return FluxResult(
        boundaries=boundaries,
        up_crossings=up_crossings,
        down_crossings=down_crossings,
        net_flux=net_flux,
        gross_flux=gross_flux,
        residence=residence,
        k_up=k_up,
        k_down=k_down,
        total_time=total_time,
        exchange_interval=exchange_interval,
    )


def direction_labels(traj: np.ndarray) -> np.ndarray:
    """Label each walker frame by the last endpoint touched.

    Returns an integer array shaped like ``traj``: ``+1`` after the bottom window (moving
    up), ``-1`` after the top window (moving down), and ``0`` before either endpoint has
    been reached.
    """
    nw = n_windows(traj)
    event = np.zeros(traj.shape, dtype=int)
    event[traj == 1] = 1
    event[traj == nw] = -1

    rows = np.arange(traj.shape[0])[:, None]
    last_event_row = np.where(event != 0, rows, -1)
    last_event_row = np.maximum.accumulate(last_event_row, axis=0)
    valid = last_event_row >= 0

    cols = np.arange(traj.shape[1])[None, :]
    label = event[np.where(valid, last_event_row, 0), cols]
    label[~valid] = 0
    return label


def replica_flow(traj: np.ndarray, exchange_interval: float = 1.0) -> ReplicaFlow:
    """Trebst-Troyer replica-flow analysis of a walker trajectory.

    See :class:`ReplicaFlow` for the definitions and the returned fields.

    Parameters
    ----------
    traj : np.ndarray
        Trajectory of shape ``(n_steps + 1, n_windows)``.
    exchange_interval : float, default 1.0
        Time between exchange attempts; sets the units of the current and round-trip rate
        (per attempt when ``1.0``).

    Returns
    -------
    ReplicaFlow
    """
    nw = n_windows(traj)
    label = direction_labels(traj)

    up_pos = traj[label == 1]
    down_pos = traj[label == -1]
    n_up = np.bincount(up_pos - 1, minlength=nw).astype(float)
    n_down = np.bincount(down_pos - 1, minlength=nw).astype(float)
    labeled = n_up + n_down
    with np.errstate(invalid="ignore", divide="ignore"):
        f_up = np.where(labeled > 0, n_up / labeled, np.nan)

    boundaries = np.arange(1, nw)
    f_drop = f_up[:-1] - f_up[1:]

    # Net current of up-labeled walkers across each boundary.
    origin = traj[:-1]
    steps = np.diff(traj, axis=0)
    up_label = label[:-1] == 1
    n_steps = origin.shape[0]
    total_time = n_steps * exchange_interval

    up_counts = np.bincount(origin[(steps == 1) & up_label] - 1, minlength=nw).astype(float)
    down_counts = np.bincount(origin[(steps == -1) & up_label] - 1, minlength=nw).astype(float)
    up_current = (up_counts[:-1] - down_counts[1:]) / total_time
    mean_current = float(np.mean(up_current))

    # Uniform occupancy -> D ~ 1/f_drop, optimal density ~ sqrt(f_drop).  Both are only
    # defined where the up-moving fraction actually falls.  A flat or rising step is
    # sampling noise in a poorly mixed ladder; it is left undefined and kept out of the
    # normalization, where upstream's clip to 1e-9 let one such boundary set the scale
    # of every other value.
    with np.errstate(invalid="ignore", divide="ignore"):
        pos_drop = np.where(f_drop > 0, f_drop, np.nan)
        diffusivity = 1.0 / pos_drop
        optimal_density = np.sqrt(pos_drop)
    if np.isfinite(pos_drop).any():
        diffusivity = diffusivity / np.nanmean(diffusivity)
        optimal_density = optimal_density / np.nanmean(optimal_density)

    traversals_per_walker = np.array([traversal_count(traj[:, k], nw) for k in range(nw)])
    traversals = int(traversals_per_walker.sum())
    round_trips = int((traversals_per_walker // 2).sum())

    return ReplicaFlow(
        f_up=f_up,
        n_up=n_up,
        n_down=n_down,
        labeled_fraction=float(np.mean(label != 0)),
        boundaries=boundaries,
        f_drop=f_drop,
        up_current=up_current,
        mean_current=mean_current,
        diffusivity=diffusivity,
        optimal_density=optimal_density,
        traversals=traversals,
        traversal_rate=traversals / total_time,
        round_trips=round_trips,
        round_trip_rate=round_trips / total_time,
        total_time=total_time,
        exchange_interval=exchange_interval,
    )


def walker_rate_constants(
    traj: np.ndarray, exchange_interval: float = 1.0
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Per-walker exchange rate constants and net drift.

    For each ``(walker, window)`` cell, counts the walker's upward/downward moves out of
    that window and divides by its residence there, giving the first-order rate constants
    and their difference (the net drift).  All arrays are ``(n_walkers, n_windows)`` indexed
    ``[walker, window - 1]``; row ``k`` is the walker that started in window ``k + 1``.
    Cells the walker never occupied are ``nan``.

    Returns
    -------
    tuple of np.ndarray
        ``(drift, k_up, k_down, residence)`` where ``drift = k_up - k_down``.
    """
    nw = n_windows(traj)
    origin = traj[:-1]
    steps = np.diff(traj, axis=0)
    cols = np.broadcast_to(np.arange(nw), origin.shape)

    residence = np.zeros((nw, nw))
    up = np.zeros((nw, nw))
    down = np.zeros((nw, nw))
    np.add.at(residence, (cols.ravel(), origin.ravel() - 1), 1.0)
    tu, ku = np.where(steps == 1)
    np.add.at(up, (ku, origin[tu, ku] - 1), 1.0)
    td, kd = np.where(steps == -1)
    np.add.at(down, (kd, origin[td, kd] - 1), 1.0)

    with np.errstate(invalid="ignore", divide="ignore"):
        k_up = np.where(residence > 0, up / residence / exchange_interval, np.nan)
        k_down = np.where(residence > 0, down / residence / exchange_interval, np.nan)
    drift = k_up - k_down
    return drift, k_up, k_down, residence


def conditioned_profile_after_hit(
    traj: np.ndarray,
    start_window: int,
    target_window: int,
    lag: int = 0,
) -> tuple[np.ndarray, Optional[int]]:
    """Occupancy of a walker after it first reaches ``target_window``.

    Returns the occupancy distribution over windows for the segment beginning ``lag`` steps
    after the first hit, plus the hit time (or ``None`` if the target was never reached).
    """
    nw = n_windows(traj)
    pos = traj[:, start_window - 1]
    hits = np.where(pos == target_window)[0]
    if len(hits) == 0:
        return np.zeros(nw, dtype=float), None

    hit_idx = int(hits[0])
    start_idx = hit_idx + lag
    if start_idx >= len(pos):
        return np.zeros(nw, dtype=float), hit_idx

    segment = pos[start_idx:]
    counts = np.bincount(segment - 1, minlength=nw).astype(float)
    return counts / len(segment), hit_idx
