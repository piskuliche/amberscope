"""Contract tests for the vendored REMD walker-diffusion numerics.

Everything here runs on **synthetic** remlog text built in-test.  amberscope owns no
benchmark data (development rule 9), and these functions are pure, so a hand-written
four-window log exercises them completely.

The two tests that matter most if this module is ever re-synced from upstream:

* :func:`test_pat_row_parses_both_remlog_dialects` -- the regex is the entire
  compatibility surface between amberscope and Amber.  It must keep parsing both
  amberstudio's own ``format_remlog_row`` output and real fixed-width ``pmemd`` rows,
  where adjacent numeric columns run together and the free-energy columns read
  ``-Infinity``.
* :func:`test_build_trajectory_skips_mirror_rows` -- each exchange block lists every pair
  twice.  Applying both halves swaps a pair and then swaps it back, which silently yields
  an identity trajectory rather than an error.
"""

from __future__ import annotations

import io
import tarfile
from pathlib import Path
from typing import Callable

import numpy as np
import pytest

from amberscope.analysis import rem

# ---------------------------------------------------------------------------------------
# Synthetic log construction
# ---------------------------------------------------------------------------------------

#: The header amberstudio's ``write_remlog_header`` emits, kept verbatim so the parser is
#: exercised against a realistic preamble it must ignore.
_HEADER = "\n".join(
    (
        "# Replica Exchange log file",
        "# numexchg is         10",
        "# REMD filenames:",
        "#   remlog= remd_sysA.log",
        "#   remtype= rem.type",
        "# Rep#, Neibr#, Temp0, PotE(x_1), PotE(x_2), left_fe, right_fe, Success, Success rate (i,i+1)",
    )
)


def _row(replica: int, neighbor: int, success: bool, rate: float = 0.5) -> str:
    """Format one row exactly as amberstudio's ``io_amber.format_remlog_row`` does."""
    flag = "T" if success else "F"
    return (
        f"{replica:6d} {neighbor:5d} {298.0:9.2f} "
        f"{-129690.32:9.2f} {-129690.32:9.2f} {-0.0:9.2f} {-0.0:9.2f} "
        f"{flag:>4} {rate:11.2f}"
    )


def _log_text(blocks: list[list[tuple[int, int, bool]]]) -> str:
    """Render exchange blocks into remlog text with the amberstudio header."""
    lines = [_HEADER]
    for number, block in enumerate(blocks, start=1):
        lines.append(f"# exchange {number:8d}")
        lines.extend(_row(rep, neigh, ok) for rep, neigh, ok in block)
    return "\n".join(lines) + "\n"


def _pairs(n_windows: int, offset: int) -> list[tuple[int, int]]:
    """Adjacent ``(low, high)`` pairs for one exchange half-step.

    ``offset`` alternates the pairing between ``(1,2),(3,4),...`` and ``(2,3),(4,5),...``,
    which is how Amber alternates exchange attempts.
    """
    return [(i, i + 1) for i in range(1 + offset, n_windows, 2)]


def _simulate(
    n_windows: int,
    n_exchanges: int,
    accept: Callable[[int], float],
    seed: int = 0,
) -> list[list[tuple[int, int, bool]]]:
    """Build exchange blocks whose acceptance at boundary ``i`` is ``accept(i)``.

    Every window appears in every block: paired windows carry their partner, unpaired ones
    carry neighbor ``-1`` (no attempt), matching what Amber writes.
    """
    rng = np.random.default_rng(seed)
    blocks: list[list[tuple[int, int, bool]]] = []
    for step in range(n_exchanges):
        pairs = _pairs(n_windows, step % 2)
        paired: dict[int, int] = {}
        for low, high in pairs:
            paired[low] = high
            paired[high] = low
        block: list[tuple[int, int, bool]] = []
        outcome = {low: bool(rng.random() < accept(low)) for low, _ in pairs}
        for window in range(1, n_windows + 1):
            partner = paired.get(window, -1)
            if partner == -1:
                block.append((window, -1, False))
            else:
                low = min(window, partner)
                block.append((window, partner, outcome[low]))
        blocks.append(block)
    return blocks


# ---------------------------------------------------------------------------------------
# Parsing
# ---------------------------------------------------------------------------------------


def test_pat_row_parses_both_remlog_dialects() -> None:
    """The regex is the whole compatibility surface with Amber; pin both dialects.

    ``pmemd`` writes fixed-width, so adjacent numeric columns run together
    (``298.00-129690.32``) and the free-energy columns may read ``-Infinity``.
    """
    amberstudio_row = _row(1, 2, True)
    pmemd_run_together = "     1     2    298.00-129690.32-129690.32 -Infinity     -0.00    T        0.50"
    pmemd_no_attempt = "     4    -1    298.00 -129690.32 -129690.32     -0.00     -0.00    F        0.00"

    for line, expected in (
        (amberstudio_row, (1, 2, True)),
        (pmemd_run_together, (1, 2, True)),
        (pmemd_no_attempt, (4, -1, False)),
    ):
        match = rem.PAT_ROW.match(line)
        assert match is not None, f"PAT_ROW failed to parse: {line!r}"
        assert (int(match.group(1)), int(match.group(2)), match.group(3) == "T") == expected

    # Header and comment lines must not be mistaken for rows.
    for line in _HEADER.splitlines():
        assert rem.PAT_ROW.match(line) is None, f"PAT_ROW matched a header line: {line!r}"


def test_parse_exchanges_groups_rows_into_blocks() -> None:
    """``# exchange`` starts a block; the trailing block is not dropped."""
    blocks = [
        [(1, 2, True), (2, 1, True), (3, 4, False), (4, 3, False)],
        [(1, -1, False), (2, 3, True), (3, 2, True), (4, -1, False)],
    ]
    parsed = rem.parse_exchanges(_log_text(blocks))
    assert parsed == blocks


def test_build_trajectory_replays_a_known_swap_sequence() -> None:
    """A hand-computed three-step replay, asserted position by position."""
    blocks = [
        # (1,2) and (3,4) both accepted.
        [(1, 2, True), (2, 1, True), (3, 4, True), (4, 3, True)],
        # Only (2,3) attempts, and is accepted; windows 1 and 4 sit out.
        [(1, -1, False), (2, 3, True), (3, 2, True), (4, -1, False)],
    ]
    traj = rem.build_trajectory(rem.parse_exchanges(_log_text(blocks)))

    assert traj.shape == (3, 4)
    np.testing.assert_array_equal(traj[0], [1, 2, 3, 4])
    np.testing.assert_array_equal(traj[1], [2, 1, 4, 3])
    np.testing.assert_array_equal(traj[2], [3, 1, 4, 2])


def test_build_trajectory_skips_mirror_rows() -> None:
    """Each pair is listed twice; applying both halves would undo the swap.

    Without the ``rep > neigh`` guard this yields the identity trajectory, which looks like
    a perfectly stuck run rather than a parsing bug -- so assert the swap actually happened
    rather than merely that the shape is right.
    """
    both_halves = rem.build_trajectory(rem.parse_exchanges(_log_text([[(1, 2, True), (2, 1, True)]])))
    np.testing.assert_array_equal(both_halves[1], [2, 1])

    # Four windows, both pairs mirrored: a double-applied swap would give [1, 2, 3, 4].
    four = rem.build_trajectory(
        rem.parse_exchanges(_log_text([[(1, 2, True), (2, 1, True), (3, 4, True), (4, 3, True)]]))
    )
    np.testing.assert_array_equal(four[1], [2, 1, 4, 3])


def test_build_trajectory_ignores_unattempted_windows() -> None:
    """A neighbor of ``-1`` means no attempt, so the walker stays put."""
    traj = rem.build_trajectory(rem.parse_exchanges(_log_text([[(1, -1, False), (2, -1, False)]])))
    np.testing.assert_array_equal(traj[1], [1, 2])


def test_build_acceptance_aligns_with_pre_swap_occupancy() -> None:
    """Row ``i`` describes attempts made from ``traj[i]``, and ``nan`` marks no attempt."""
    blocks = [
        [(1, 2, True), (2, 1, True), (3, -1, False)],
        [(1, -1, False), (2, 3, False), (3, 2, False)],
    ]
    exchanges = rem.parse_exchanges(_log_text(blocks))
    traj = rem.build_trajectory(exchanges)
    accept = rem.build_acceptance(exchanges)

    assert accept.shape == (traj.shape[0] - 1, traj.shape[1])
    np.testing.assert_array_equal(accept[0][:2], [1.0, 1.0])
    assert np.isnan(accept[0][2]), "window 3 made no attempt in block 0"
    assert np.isnan(accept[1][0]), "window 1 made no attempt in block 1"
    np.testing.assert_array_equal(accept[1][1:], [0.0, 0.0])


def test_empty_log_raises_rather_than_returning_an_empty_array() -> None:
    """A log with no exchange blocks is a broken input, not a zero-length result."""
    for build in (rem.build_trajectory, rem.build_acceptance):
        with pytest.raises(ValueError, match="no exchange blocks"):
            build([])


# ---------------------------------------------------------------------------------------
# read_log_text: the divergence from upstream
# ---------------------------------------------------------------------------------------


def test_read_log_text_reads_a_plain_log(tmp_path: Path) -> None:
    text = _log_text([[(1, 2, True), (2, 1, True)]])
    path = tmp_path / "remd_sysA.log"
    path.write_text(text)
    assert rem.read_log_text(path) == text


def test_read_log_text_decompresses_zst_and_tar_zst(tmp_path: Path) -> None:
    """Both compressed forms go through ``zstandard``, not an external ``tar``.

    This is the deliberate divergence from upstream: shelling out required a ``tar`` built
    with zstd support, which is not guaranteed on a compute host.
    """
    zstandard = pytest.importorskip("zstandard")
    text = _log_text([[(1, 2, True), (2, 1, True)]])
    compressor = zstandard.ZstdCompressor()

    plain_zst = tmp_path / "remd_sysA.log.zst"
    plain_zst.write_bytes(compressor.compress(text.encode()))
    assert rem.read_log_text(plain_zst) == text

    payload = text.encode()
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as archive:
        info = tarfile.TarInfo("remd_sysA.log")
        info.size = len(payload)
        archive.addfile(info, io.BytesIO(payload))
    tar_zst = tmp_path / "remd_sysA.log.tar.zst"
    tar_zst.write_bytes(compressor.compress(buffer.getvalue()))
    assert rem.read_log_text(tar_zst) == text


def test_tar_archive_ignores_non_log_members(tmp_path: Path) -> None:
    """A bundled mdout must not inject swaps into the replay.

    Upstream's ``tar -xOf`` concatenated every member. Any line matching PAT_ROW -- two
    leading integers and a trailing T/F plus a float, not an implausible Amber table shape --
    would be appended to whichever exchange block was open.
    """
    zstandard = pytest.importorskip("zstandard")
    text = _log_text([[(1, 2, True), (2, 1, True)]])
    decoy = "     9     9    300.00 -1.00 -1.00 -0.00 -0.00    T        0.99\n"

    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as archive:
        for name, payload in (("remd_sysA.log", text.encode()), ("mdout", decoy.encode())):
            info = tarfile.TarInfo(name)
            info.size = len(payload)
            archive.addfile(info, io.BytesIO(payload))
    path = tmp_path / "bundle.tar.zst"
    path.write_bytes(zstandard.ZstdCompressor().compress(buffer.getvalue()))

    # Replica 9 would imply a 9-window ladder if the decoy leaked in.
    traj = rem.parse_log(path)
    assert traj.shape[1] == 2


def test_tar_members_are_joined_with_a_newline(tmp_path: Path) -> None:
    """A member lacking a trailing newline must not fuse onto the next member's first line."""
    zstandard = pytest.importorskip("zstandard")
    first = _log_text([[(1, 2, True), (2, 1, True)]]).rstrip("\n")  # no trailing newline
    second = "# exchange        2\n" + _row(1, 2, True) + "\n" + _row(2, 1, True) + "\n"

    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as archive:
        for name, payload in (("a_remd.log", first.encode()), ("b_remd.log", second.encode())):
            info = tarfile.TarInfo(name)
            info.size = len(payload)
            archive.addfile(info, io.BytesIO(payload))
    path = tmp_path / "bundle.tar.zst"
    path.write_bytes(zstandard.ZstdCompressor().compress(buffer.getvalue()))

    # Both exchange markers survive, so both blocks replay: 2 exchanges -> 3 rows.
    assert rem.parse_log(path).shape[0] == 3


def test_tar_archive_with_no_log_member_raises(tmp_path: Path) -> None:
    zstandard = pytest.importorskip("zstandard")
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as archive:
        info = tarfile.TarInfo("mdout")
        payload = b"nothing useful\n"
        info.size = len(payload)
        archive.addfile(info, io.BytesIO(payload))
    path = tmp_path / "bundle.tar.zst"
    path.write_bytes(zstandard.ZstdCompressor().compress(buffer.getvalue()))

    with pytest.raises(ValueError, match="no log-like member"):
        rem.read_log_text(path)


def test_decompression_is_bounded(tmp_path: Path) -> None:
    """An operator-supplied archive must not be able to exhaust memory on a shared host."""
    zstandard = pytest.importorskip("zstandard")
    path = tmp_path / "big.log.zst"
    path.write_bytes(zstandard.ZstdCompressor().compress(b"x" * 4096))

    with pytest.raises(ValueError, match="decompresses to more than"):
        rem._decompress_zst(path, max_output_bytes=64)


def test_blocks_with_no_parseable_rows_raise_a_domain_error() -> None:
    """The most likely real-world failure: Amber changes its row format.

    PAT_EXCHANGE still matches, PAT_ROW stops, and the bare stdlib
    "max() arg is an empty sequence" names nothing about remlog parsing.
    """
    text = "# exchange        1\nsome unrecognised row format\n"
    exchanges = rem.parse_exchanges(text)
    assert exchanges == [[]], "the block is found but empty"
    with pytest.raises(ValueError, match="PAT_ROW may not match"):
        rem.build_trajectory(exchanges)


def test_parse_log_with_acceptance_round_trips_from_disk(tmp_path: Path) -> None:
    blocks = [[(1, 2, True), (2, 1, True)], [(1, 2, False), (2, 1, False)]]
    path = tmp_path / "remd_sysA.log"
    path.write_text(_log_text(blocks))

    traj, accept = rem.parse_log_with_acceptance(path)
    np.testing.assert_array_equal(traj, rem.parse_log(path))
    assert traj.shape == (3, 2)
    assert accept.shape == (2, 2)


# ---------------------------------------------------------------------------------------
# Analyses
# ---------------------------------------------------------------------------------------


@pytest.fixture
def mixing_trajectory() -> np.ndarray:
    """A well-mixed 6-window ladder: every boundary accepts most of the time."""
    blocks = _simulate(6, 4000, accept=lambda _: 0.8, seed=7)
    return rem.build_trajectory(blocks)


def test_exchange_flux_endpoint_rates_are_nan(mixing_trajectory: np.ndarray) -> None:
    """There is no boundary above the top window, nor below the bottom one."""
    flux = rem.exchange_flux(mixing_trajectory)
    assert np.isnan(flux.k_up[-1])
    assert np.isnan(flux.k_down[0])
    assert np.all(np.isfinite(flux.k_up[:-1]))
    assert np.all(np.isfinite(flux.k_down[1:]))


def test_net_flux_is_zero_across_every_boundary(mixing_trajectory: np.ndarray) -> None:
    """The walkers are a permutation of the windows at every step.

    So the net current across any boundary is identically zero -- a structural identity,
    not a statistical one, and therefore the sharpest available consistency check.
    """
    flux = rem.exchange_flux(mixing_trajectory)
    np.testing.assert_allclose(flux.net_flux, 0.0, atol=1e-12)


def test_exchange_flux_warns_through_the_callback_not_stdout() -> None:
    """The divergence from upstream: a callback, so a work node can route this to node.log.

    A multi-window jump cannot occur in a well-formed log, so it is synthesized directly.
    """
    messages: list[str] = []
    jumping = np.array([[1, 2, 3], [3, 2, 1]])
    rem.exchange_flux(jumping, warn=messages.append)
    assert len(messages) == 1
    assert "multi-window jumps" in messages[0]

    # The default is silence: no callback, no output, no exception.
    rem.exchange_flux(jumping)


def test_replica_flow_f_up_decreases_from_one_to_zero(mixing_trajectory: np.ndarray) -> None:
    """``f_up`` is the fraction of up-movers; it must fall monotonically across the ladder.

    Checked as a trend rather than pointwise: sampling noise can invert an individual
    neighbouring pair without the profile being wrong.
    """
    flow = rem.replica_flow(mixing_trajectory)
    assert flow.f_up[0] > 0.9, "walkers at the bottom window have just come from it"
    assert flow.f_up[-1] < 0.1, "walkers at the top window have just come from it"
    assert flow.f_up[0] > flow.f_up[len(flow.f_up) // 2] > flow.f_up[-1]
    assert flow.labeled_fraction > 0.9
    assert flow.round_trips > 0, "a well-mixed ladder must complete round trips"


def test_replica_flow_finds_an_injected_bottleneck() -> None:
    """A boundary that never accepts is the diffusion bottleneck, by construction.

    With no crossing at boundary ``b``, walkers below only ever touch the bottom window and
    walkers above only the top, so ``f_up`` steps from 1 to 0 exactly there.
    """
    bottleneck = 3
    blocks = _simulate(6, 2000, accept=lambda low: 0.0 if low == bottleneck else 0.8, seed=11)
    flow = rem.replica_flow(rem.build_trajectory(blocks))

    assert int(flow.boundaries[int(np.argmax(flow.f_drop))]) == bottleneck
    assert flow.round_trips == 0, "no walker can traverse a sealed boundary"


def test_optimal_density_peaks_at_the_bottleneck_and_averages_to_one() -> None:
    """The suggested reweighting adds windows where the flow drops most."""
    bottleneck = 2
    blocks = _simulate(5, 2000, accept=lambda low: 0.02 if low == bottleneck else 0.8, seed=13)
    flow = rem.replica_flow(rem.build_trajectory(blocks))

    assert int(flow.boundaries[int(np.argmax(flow.optimal_density))]) == bottleneck
    np.testing.assert_allclose(np.mean(flow.optimal_density), 1.0, rtol=1e-9)
    np.testing.assert_allclose(np.mean(flow.diffusivity), 1.0, rtol=1e-9)


def test_exchange_probability_by_walker_recovers_the_simulated_acceptance() -> None:
    """The pooled per-window marginal must match the acceptance that was simulated."""
    blocks = _simulate(4, 4000, accept=lambda _: 0.6, seed=17)
    traj = rem.build_trajectory(blocks)
    accept = rem.build_acceptance(blocks)

    prob, attempts, marginal = rem.exchange_probability_by_walker(traj, accept)
    assert prob.shape == attempts.shape == (4, 4)
    np.testing.assert_allclose(np.nanmean(marginal), 0.6, atol=0.05)
    assert attempts.sum() == np.count_nonzero(~np.isnan(accept))


def test_exchange_probability_rejects_misaligned_acceptance(mixing_trajectory: np.ndarray) -> None:
    """The alignment between ``accept[i]`` and ``traj[i]`` is load-bearing; fail loudly."""
    with pytest.raises(ValueError, match="does not match trajectory"):
        rem.exchange_probability_by_walker(mixing_trajectory, np.zeros((3, 3)))


def test_direction_labels_are_zero_until_an_endpoint_is_touched() -> None:
    """A walker carries no direction label before it has reached either end.

    Three windows, so window 2 is genuinely interior -- on a two-window ladder every window
    is an endpoint and the unlabeled state is unreachable.
    """
    traj = np.array([[2, 1, 3], [2, 1, 3], [1, 2, 3]])
    labels = rem.direction_labels(traj)
    assert labels[0, 0] == 0, "walker 0 starts at interior window 2, having touched neither end"
    assert labels[1, 0] == 0, "still interior"
    assert labels[2, 0] == 1, "walker 0 has now touched the bottom window, so it is moving up"
    assert labels[0, 2] == -1, "walker 2 starts at the top window"


def test_traversal_count_needs_both_endpoints() -> None:
    """Touching one end repeatedly is not a traversal."""
    assert rem.traversal_count(np.array([1, 2, 1, 2, 1]), 4) == 0
    assert rem.traversal_count(np.array([1, 2, 3, 4]), 4) == 1
    assert rem.traversal_count(np.array([1, 4, 1, 4]), 4) == 3


def test_a_round_trip_is_two_traversals() -> None:
    """One way across the ladder is not a round trip; there and back is one."""
    assert rem.roundtrip_count(np.array([1, 2, 3, 4]), 4) == 0
    assert rem.roundtrip_count(np.array([1, 4, 1]), 4) == 1
    assert rem.roundtrip_count(np.array([1, 4, 1, 4]), 4) == 1
    assert rem.roundtrip_count(np.array([1, 4, 1, 4, 1]), 4) == 2


def test_replica_flow_counts_round_trips_per_walker() -> None:
    """Two walkers with one traversal each have made no round trip between them."""
    traj = np.array([[1, 2, 3], [2, 1, 3], [3, 1, 2], [3, 2, 1]])
    flow = rem.replica_flow(traj)
    assert flow.traversals == 2
    assert flow.round_trips == 0
    assert list(rem.traversals_by_window(traj)) == [1, 0, 1]
    assert list(rem.roundtrips_by_window(traj)) == [0, 0, 0]


def test_replica_flow_leaves_density_undefined_where_f_up_does_not_fall() -> None:
    """A sealed boundary makes ``f_up`` flat on both sides of it.

    Those flat steps carry no information about diffusivity, so they are ``nan``, and the
    one real drop is normalized on its own rather than against a clipped outlier.
    """
    blocks = _simulate(6, 2000, accept=lambda low: 0.0 if low == 3 else 0.8, seed=11)
    flow = rem.replica_flow(rem.build_trajectory(blocks))

    defined = np.isfinite(flow.optimal_density)
    assert list(flow.boundaries[defined]) == [3]
    assert flow.optimal_density[defined] == pytest.approx([1.0])
    assert flow.diffusivity[defined] == pytest.approx([1.0])
    assert np.isnan(flow.diffusivity[~defined]).all()


def test_traversal_times_are_gaps_between_endpoint_events() -> None:
    """Two traversals make one round trip, so durations come in consecutive gaps."""
    # A 3-window ladder whose walkers bounce end to end: each column visits both endpoints.
    traj = np.array([[1, 2, 3], [3, 2, 1], [1, 2, 3]])
    durations = rem.traversal_times(traj)
    assert durations.size > 0
    assert np.all(durations > 0)


def test_occupancy_probabilities_rows_sum_to_one(mixing_trajectory: np.ndarray) -> None:
    probs = rem.occupancy_probabilities(mixing_trajectory)
    assert probs.shape == (6, 6)
    np.testing.assert_allclose(probs.sum(axis=1), 1.0)
    np.testing.assert_allclose(rem.native_profile(mixing_trajectory, 1).sum(), 1.0)


def test_walker_rate_constants_drift_is_the_difference_of_the_rates(mixing_trajectory: np.ndarray) -> None:
    drift, k_up, k_down, residence = rem.walker_rate_constants(mixing_trajectory)
    assert drift.shape == k_up.shape == k_down.shape == residence.shape == (6, 6)
    finite = np.isfinite(drift)
    np.testing.assert_allclose(drift[finite], (k_up - k_down)[finite])


def test_msd_grows_away_from_the_starting_window(mixing_trajectory: np.ndarray) -> None:
    """Displacement is measured from each walker's own start, so it begins at zero."""
    displacement = rem.msd(mixing_trajectory)
    assert displacement.shape == (6, mixing_trajectory.shape[0])
    np.testing.assert_array_equal(displacement[:, 0], 0)
    assert displacement[:, -1].mean() > 0


def test_block_replica_flow_splits_into_contiguous_blocks(mixing_trajectory: np.ndarray) -> None:
    """A converged run gives overlapping per-block profiles; here just pin the shape."""
    blocks = rem.block_replica_flow(mixing_trajectory, n_blocks=3)
    assert len(blocks) == 3
    assert all(block.f_up.shape == (6,) for block in blocks)


def test_conditioned_profile_reports_a_miss_rather_than_guessing() -> None:
    """A target the walker never reaches returns ``None``, not an empty distribution."""
    traj = np.array([[1, 2], [1, 2], [1, 2]])
    profile, hit = rem.conditioned_profile_after_hit(traj, start_window=1, target_window=2)
    assert hit is None
    np.testing.assert_array_equal(profile, [0.0, 0.0])


def test_sample_windows_spans_the_ladder(mixing_trajectory: np.ndarray) -> None:
    assert rem.sample_windows(mixing_trajectory, n=3) == [1, 3, 6]
    # Fewer windows than requested returns every one of them.
    assert rem.sample_windows(np.zeros((2, 2), dtype=int), n=5) == [1, 2]


def test_acceptance_is_window_indexed_while_the_trajectory_is_walker_indexed() -> None:
    """The two arrays have the same shape and different column meaning.

    This is the easiest way to produce a plausible-but-wrong acceptance number
    (ATTMOS/amberscope#17 review), and it is invisible at ``t == 0`` because the walker
    permutation is the identity there. So this pins it at a step where it is *not*.
    """
    blocks = [
        # Step 0: swap (1,2) and (3,4), so the permutation is non-identity from step 1 on.
        [(1, 2, True), (2, 1, True), (3, 4, True), (4, 3, True)],
        # Step 1: only window 1 and window 2 attempt; windows 3 and 4 sit out.
        [(1, 2, False), (2, 1, False), (3, -1, False), (4, -1, False)],
    ]
    exchanges = rem.parse_exchanges(_log_text(blocks))
    traj = rem.build_trajectory(exchanges)
    accept = rem.build_acceptance(exchanges)

    # After step 0 the walkers are permuted: walker 0 sits in window 2, walker 2 in window 4.
    np.testing.assert_array_equal(traj[1], [2, 1, 4, 3])

    # `accept` is keyed by WINDOW: windows 1 and 2 attempted, windows 3 and 4 did not.
    np.testing.assert_array_equal(accept[1][:2], [0.0, 0.0])
    assert np.isnan(accept[1][2]) and np.isnan(accept[1][3])

    # Walker 2 sits in window 4, which made no attempt. Reading `accept[1, 2]` -- the
    # walker index -- would say "window 3", also nan here, so use walker 3 to separate them:
    # walker 3 sits in window 3 (no attempt) while `accept[1, 3]` is window 4 (no attempt).
    # The unambiguous case is walker 1, which sits in window 1 and DID attempt.
    walker = 1
    window_of_walker = traj[1, walker]
    assert window_of_walker == 1
    assert accept[1, window_of_walker - 1] == 0.0, "correct: translate walker -> window"

    # And the naive read lands on a different column entirely.
    assert window_of_walker - 1 != walker, "the two conventions genuinely disagree here"


def test_exchange_probability_by_walker_does_the_translation() -> None:
    """The public consumer credits an outcome to the walker that made it, not to the window.

    Hand-computed: walker 0 starts in window 1 and both windows accept at step 0, so its
    single attempt at window 1 succeeded.
    """
    blocks = [
        [(1, 2, True), (2, 1, True)],
        [(1, 2, False), (2, 1, False)],
    ]
    exchanges = rem.parse_exchanges(_log_text(blocks))
    traj = rem.build_trajectory(exchanges)
    accept = rem.build_acceptance(exchanges)

    prob, attempts, marginal = rem.exchange_probability_by_walker(traj, accept)

    # Walker 0: window 1 at t=0 (accepted), window 2 at t=1 (rejected).
    assert attempts[0, 0] == 1.0 and prob[0, 0] == 1.0
    assert attempts[0, 1] == 1.0 and prob[0, 1] == 0.0
    # Pooled over walkers, each window saw one accept and one reject.
    np.testing.assert_allclose(marginal, [0.5, 0.5])
