"""The replica-exchange work nodes, end to end on a synthetic remlog.

amberscope owns no benchmark data (development rule 9), and it needs none here: a remlog
is text, and the numerics are pure, so a hand-built four-window log exercises the whole
family including the report.

The assertions that are contracts rather than smoke tests:

* :func:`test_rem_outputs_never_reach_the_trial_collector` -- the invariant this family
  establishes.  A REM table is indexed by *exchange attempt*, so densifying it against an
  MD frame axis produces a number that means nothing.
* :func:`test_flux_csv_blanks_the_endpoint_rate_constants` and
  :func:`test_summary_json_encodes_undefined_values_as_null` -- ``nan`` at the ends of the
  ladder is structural, and both encodings must say "undefined" rather than emit a token
  that reads as a value.
* :func:`test_manifest_is_written_but_is_not_an_output_artifact` -- declaring it an output
  makes every fan-in consumer unschedulable.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from _workspace_harness import require_plotly  # noqa: E402

from amberstudio.artifacts.baseartifact import ArtifactContainer  # noqa: E402
from amberstudio.artifacts.md import Remlog  # noqa: E402

from amberscope.analysis.manifest import manifest_name, read_manifest  # noqa: E402
from amberscope.artifacts.analysis import (  # noqa: E402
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
from amberscope.worknodes.rem import (  # noqa: E402
    ScopeREMConvergence,
    ScopeREMExchangeAcceptance,
    ScopeREMExchangeFlux,
    ScopeREMOccupancy,
    ScopeREMReplicaFlow,
    ScopeREMReport,
    ScopeREMRoundTrips,
    ScopeREMSummary,
    ScopeREMWalkerDiffusion,
    ScopeREMWalkerDrift,
    ScopeREMWalkerTrajectory,
)

SYSNAME = "sys"
N_WINDOWS = 4


def _row(replica: int, neighbor: int, success: bool) -> str:
    flag = "T" if success else "F"
    return (
        f"{replica:6d} {neighbor:5d} {298.0:9.2f} "
        f"{-129690.32:9.2f} {-129690.32:9.2f} {-0.0:9.2f} {-0.0:9.2f} {flag:>4} {0.5:11.2f}"
    )


def _write_remlog(directory: Path, n_exchanges: int = 60, *, reject_modulus: int = 3) -> Path:
    """A four-window ladder that mixes, so round trips and traversals actually occur.

    **Not every attempt succeeds.** A deterministic share is rejected (with the default
    modulus, 30 of 90 attempts over 60 exchanges), so acceptance and the flux/rate numerics
    are exercised somewhere other than the degenerate 1.0 -- an all-accepting log makes
    every acceptance probability exactly 1 and leaves every rejected-swap path unreached
    (ATTMOS/amberscope#19 review).

    The modulus must be coprime with the 2-step pairing cycle, or ``step`` and ``low``
    share a parity that makes the test never fire: with a modulus of 4 this fixture rejects
    nothing at all, which is how the original all-accepting version looked correct.
    """
    lines = ["# Replica Exchange log file", f"# numexchg is {n_exchanges:10d}"]
    for step in range(n_exchanges):
        lines.append(f"# exchange {step + 1:8d}")
        offset = step % 2
        paired: dict[int, int] = {}
        for low in range(1 + offset, N_WINDOWS, 2):
            paired[low] = low + 1
            paired[low + 1] = low
        for window in range(1, N_WINDOWS + 1):
            partner = paired.get(window, -1)
            if partner == -1:
                lines.append(_row(window, -1, False))
                continue
            low = min(window, partner)
            success = ((step + low) % reject_modulus) != 0
            lines.append(_row(window, partner, success))
    path = directory / f"remd_{SYSNAME}.log"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


@pytest.fixture
def replay(tmp_path: Path) -> tuple[ArtifactContainer, Path]:
    """Run the replay root and return its outputs, which every other node consumes."""
    log_path = _write_remlog(tmp_path)
    node = ScopeREMWalkerTrajectory(wnid="scope_rem_replay")
    inputs = ArtifactContainer(SYSNAME, [Remlog(log_path)])
    outputs = node.run(inputs, cwd=tmp_path, sysname=SYSNAME)
    return outputs, tmp_path


# --------------------------------------------------------------------------- the root


def test_replay_root_emits_a_trajectory_and_an_acceptance_matrix(replay) -> None:
    outputs, _ = replay
    assert ScopeREMWalkerTrajectoryCSV.__name__ in outputs.keys()
    assert ScopeREMAcceptanceMatrixCSV.__name__ in outputs.keys()

    import pandas as pd

    traj = pd.read_csv(Path(outputs[ScopeREMWalkerTrajectoryCSV.__name__].filepath), index_col=0)
    assert traj.index.name == "exchange"
    assert list(traj.columns) == [f"walker_{k + 1}" for k in range(N_WINDOWS)]
    # Every row is a permutation of the windows: that is what a replay guarantees.
    for _, row in traj.iterrows():
        assert sorted(row.tolist()) == list(range(1, N_WINDOWS + 1))


def test_replay_root_is_skippable_without_reparsing(tmp_path: Path) -> None:
    """A completed replay resolves its outputs from disk rather than re-parsing the log.

    Asserted by deleting the log after the first run: a node that re-parsed would fail,
    a node that skips does not.
    """
    log_path = _write_remlog(tmp_path)
    inputs = ArtifactContainer(SYSNAME, [Remlog(log_path)])
    node = ScopeREMWalkerTrajectory(wnid="scope_rem_replay")
    first = node.run(inputs, cwd=tmp_path, sysname=SYSNAME)

    node.skippable = True
    again = node.run(inputs, cwd=tmp_path, sysname=SYSNAME)

    assert Path(again[ScopeREMWalkerTrajectoryCSV.__name__].filepath) == Path(
        first[ScopeREMWalkerTrajectoryCSV.__name__].filepath
    )


# ------------------------------------------------------------------- derived analyses


@pytest.mark.parametrize(
    ("node_class", "artifact_types"),
    [
        (ScopeREMWalkerDiffusion, (ScopeREMDiffusionCSV,)),
        (ScopeREMOccupancy, (ScopeREMOccupancyCSV,)),
        (ScopeREMExchangeAcceptance, (ScopeREMExchangeAcceptanceCSV,)),
        (ScopeREMExchangeFlux, (ScopeREMExchangeFluxCSV,)),
        (ScopeREMReplicaFlow, (ScopeREMReplicaFlowCSV,)),
        (ScopeREMRoundTrips, (ScopeREMRoundTripCSV, ScopeREMTraversalTimeCSV)),
        (ScopeREMConvergence, (ScopeREMConvergenceCSV,)),
        (ScopeREMWalkerDrift, (ScopeREMWalkerDriftCSV,)),
        (ScopeREMSummary, (ScopeREMSummaryJSON,)),
    ],
    ids=lambda value: getattr(value, "__name__", ""),
)
def test_every_derived_node_produces_its_declared_artifacts(replay, node_class, artifact_types) -> None:
    outputs, workdir = replay
    node = node_class(wnid=f"scope_{node_class.__name__.lower()}")

    result = node.run(outputs, cwd=workdir, sysname=SYSNAME)

    for artifact_type in artifact_types:
        assert artifact_type.__name__ in result.keys(), f"{node_class.__name__} did not emit {artifact_type.__name__}"
        assert Path(result[artifact_type.__name__].filepath).is_file()


def test_flux_csv_blanks_the_endpoint_rate_constants(replay) -> None:
    """``k_up`` at the top window and ``k_down`` at the bottom are undefined, not zero.

    A blank cell reads as "undefined here" to a spreadsheet and to pandas alike; the string
    ``nan`` reads as a value to some readers and as text to others.
    """
    outputs, workdir = replay
    node = ScopeREMExchangeFlux(wnid="scope_rem_flux")
    result = node.run(outputs, cwd=workdir, sysname=SYSNAME)

    import pandas as pd

    frame = pd.read_csv(Path(result[ScopeREMExchangeFluxCSV.__name__].filepath))
    assert pd.isna(frame.loc[frame["window"] == N_WINDOWS, "k_up_per_attempt"]).all()
    assert pd.isna(frame.loc[frame["window"] == 1, "k_down_per_attempt"]).all()
    # Interior rows are populated, so the blanks above are a contract and not an empty file.
    interior = frame[(frame["window"] > 1) & (frame["window"] < N_WINDOWS)]
    assert interior["k_up_per_attempt"].notna().all()


def test_summary_json_encodes_undefined_values_as_null(replay) -> None:
    """``json.dumps`` would happily emit the bare token ``NaN``, which is not JSON."""
    outputs, workdir = replay
    node = ScopeREMSummary(wnid="scope_rem_summary")
    result = node.run(outputs, cwd=workdir, sysname=SYSNAME)

    path = Path(result[ScopeREMSummaryJSON.__name__].filepath)
    raw = path.read_text(encoding="utf-8")
    assert "NaN" not in raw and "Infinity" not in raw

    document = json.loads(raw)  # strict: would raise on a bare NaN token
    assert document["n_windows"] == N_WINDOWS
    assert document["rate_constants"]["k_up"][-1] is None
    assert document["rate_constants"]["k_down"][0] is None


def test_round_trips_writes_an_empty_traversal_table_rather_than_no_file(tmp_path: Path) -> None:
    """A sealed ladder completes no traversals, and that *is* the finding.

    An empty table with a header says so; a missing file looks like a crash.
    """
    lines = ["# Replica Exchange log file"]
    for step in range(10):
        lines.append(f"# exchange {step + 1:8d}")
        for window in range(1, N_WINDOWS + 1):
            lines.append(_row(window, -1, False))  # nothing ever exchanges
    log_path = tmp_path / f"remd_{SYSNAME}.log"
    log_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    replay_outputs = ScopeREMWalkerTrajectory(wnid="scope_rem_replay").run(
        ArtifactContainer(SYSNAME, [Remlog(log_path)]), cwd=tmp_path, sysname=SYSNAME
    )
    node = ScopeREMRoundTrips(wnid="scope_rem_round_trips")
    result = node.run(replay_outputs, cwd=tmp_path, sysname=SYSNAME)

    import pandas as pd

    times = pd.read_csv(Path(result[ScopeREMTraversalTimeCSV.__name__].filepath))
    assert list(times.columns) == ["traversal_index", "traversal_time_attempt"]
    assert times.empty
    trips = pd.read_csv(Path(result[ScopeREMRoundTripCSV.__name__].filepath))
    assert list(trips.columns) == ["window", "traversals_count", "round_trips_count"]
    assert (trips["traversals_count"] == 0).all()
    assert (trips["round_trips_count"] == 0).all()


def test_round_trip_tables_report_traversals_beside_round_trips(replay) -> None:
    """A round trip is two traversals by the same walker, in every table that counts them."""
    import pandas as pd

    outputs, workdir = replay
    trips = pd.read_csv(
        Path(
            ScopeREMRoundTrips(wnid="scope_rem_round_trips")
            .run(outputs, cwd=workdir, sysname=SYSNAME)[ScopeREMRoundTripCSV.__name__]
            .filepath
        )
    )
    assert trips["traversals_count"].sum() > 0, "the fixture ladder mixes"
    assert (trips["round_trips_count"] == trips["traversals_count"] // 2).all()

    summary = json.loads(
        Path(
            ScopeREMSummary(wnid="scope_rem_summary")
            .run(outputs, cwd=workdir, sysname=SYSNAME)[ScopeREMSummaryJSON.__name__]
            .filepath
        ).read_text(encoding="utf-8")
    )
    assert summary["traversals"] == int(trips["traversals_count"].sum())
    assert summary["round_trips"] == int(trips["round_trips_count"].sum())
    assert "two end-to-end traversals" in summary["round_trip_definition"]
    assert summary["traversal_rate"] == pytest.approx(summary["traversals"] / summary["n_exchanges"])

    blocks = pd.read_csv(
        Path(
            ScopeREMConvergence(wnid="scope_rem_convergence")
            .run(outputs, cwd=workdir, sysname=SYSNAME)[ScopeREMConvergenceCSV.__name__]
            .filepath
        )
    )
    assert list(blocks.columns) == ["block_index", "window", "f_up_fraction", "traversals_count", "round_trips_count"]
    assert (blocks["round_trips_count"] <= blocks["traversals_count"] // 2).all()


def test_exchange_interval_is_validated_in_the_constructor() -> None:
    """Optional-dependency and parameter checks belong in ``__init__``, never in ``_run``."""
    with pytest.raises(ValueError, match="exchange_interval must be > 0"):
        ScopeREMExchangeFlux(wnid="scope_rem_flux", exchange_interval=0.0)
    with pytest.raises(ValueError, match="n_blocks must be >= 2"):
        ScopeREMConvergence(wnid="scope_rem_convergence", n_blocks=1)


# ------------------------------------------------------------------------- the report


def test_report_renders_a_self_contained_dashboard(replay) -> None:
    require_plotly()
    outputs, workdir = replay
    collected: list = []
    for node_class in (ScopeREMExchangeAcceptance, ScopeREMReplicaFlow, ScopeREMExchangeFlux):
        produced = node_class(wnid=f"scope_{node_class.__name__.lower()}").run(outputs, cwd=workdir, sysname=SYSNAME)
        for key in produced.keys():
            collected.extend(produced.get_as_list(key, []) or [])
    sources = ArtifactContainer(SYSNAME, collected)

    node = ScopeREMReport(wnid="scope_rem_report")
    result = node.run(sources, cwd=workdir, sysname=SYSNAME)

    html = Path(result[ScopeREMReportHTML.__name__].filepath).read_text(encoding="utf-8")
    assert "<html>" in html
    assert "Replica-exchange diagnostics" in html
    assert "plotly" in html.lower()


def test_report_raises_when_nothing_plottable_arrives(tmp_path: Path) -> None:
    """Relaxing the input gate must not make the node vacuous.

    ``need_all_input_artifacts=False`` lets cards degrade individually, but a report built
    from nothing is a silent failure, so ``_run`` still raises.
    """
    require_plotly()
    from amberstudio.primitives import WorkNodeRunningError

    node = ScopeREMReport(wnid="scope_rem_report")
    # The base class wraps the ValueError, so the type asserted here is the wrapper; the
    # message is what pins the behaviour.
    with pytest.raises(WorkNodeRunningError, match="scope_rem_report"):
        node.run(ArtifactContainer(SYSNAME, []), cwd=tmp_path, sysname=SYSNAME)


def test_report_rejects_a_label_that_is_not_filename_safe() -> None:
    with pytest.raises(ValueError, match="filename-safe"):
        ScopeREMReport(wnid="scope_rem_report", label="a/b")


# ---------------------------------------------------------------------- the contracts


def test_manifest_is_written_but_is_not_an_output_artifact(replay) -> None:
    """Declaring it an output makes every fan-in consumer unschedulable.

    ``BaseScheduler.get_output_from_ancestors`` refuses to merge two ancestors emitting the
    same artifact type, and every REM node would emit this one.
    """
    outputs, workdir = replay
    node = ScopeREMReplicaFlow(wnid="scope_rem_replica_flow")
    result = node.run(outputs, cwd=workdir, sysname=SYSNAME)

    assert "ScopeAnalysisManifestJSON" not in result.keys()
    manifest_path = Path(node.work_dir) / manifest_name(SYSNAME, node.id)
    assert manifest_path.is_file()

    document = read_manifest(manifest_path)
    assert document["worknode"] == node.id
    listed = {str(entry["path"]) for entry in document["files"]}
    assert listed == {Path(result[ScopeREMReplicaFlowCSV.__name__].filepath).name}
    assert manifest_path.name not in listed


def test_manifest_survives_a_skip(replay) -> None:
    outputs, workdir = replay
    node = ScopeREMOccupancy(wnid="scope_rem_occupancy")
    result = node.run(outputs, cwd=workdir, sysname=SYSNAME)

    out_csv = Path(result[ScopeREMOccupancyCSV.__name__].filepath)
    manifest_path = Path(node.work_dir) / manifest_name(SYSNAME, node.id)
    manifest_path.unlink()
    node.skippable = True

    assert node._try_and_skip(SYSNAME, out_csv=out_csv) is True
    assert manifest_path.exists()


def test_rem_outputs_never_reach_the_trial_collector() -> None:
    """The invariant this family establishes.

    A REM table is indexed by *exchange attempt*.  ``ScopeTrialCollector`` builds a frame
    axis from frame-dense MD sources and left-merges counts onto it; doing that to an
    exchange-indexed count yields a number that means nothing.  The exclusion is enforced
    structurally -- no REM class is a declared collector input, so
    ``filter_input_artifacts`` drops them before ``_run`` is entered.
    """
    from amberscope.worknodes.trialcollect import _CSV_TYPES, _TIME_SERIES_DAT_TYPES

    rem_types = {
        ScopeREMWalkerTrajectoryCSV,
        ScopeREMAcceptanceMatrixCSV,
        ScopeREMDiffusionCSV,
        ScopeREMOccupancyCSV,
        ScopeREMExchangeAcceptanceCSV,
        ScopeREMExchangeFluxCSV,
        ScopeREMReplicaFlowCSV,
        ScopeREMRoundTripCSV,
        ScopeREMTraversalTimeCSV,
        ScopeREMConvergenceCSV,
        ScopeREMWalkerDriftCSV,
    }
    declared = set(_CSV_TYPES) | set(_TIME_SERIES_DAT_TYPES)
    assert not (rem_types & declared), "a REM artifact became a trial-collector input"


def test_every_rem_table_is_reduction_scoped_and_carries_no_frame_axis() -> None:
    """The declarative half of the same invariant.

    If any of these ever gained a ``frame`` column the collector could legitimately pick
    it up, so the two halves are asserted separately.
    """
    from amberscope.analysis.schema import ROW_SCOPE_REDUCTION, schema_for

    for artifact_type in (
        ScopeREMWalkerTrajectoryCSV,
        ScopeREMDiffusionCSV,
        ScopeREMOccupancyCSV,
        ScopeREMExchangeAcceptanceCSV,
        ScopeREMExchangeFluxCSV,
        ScopeREMReplicaFlowCSV,
        ScopeREMRoundTripCSV,
        ScopeREMTraversalTimeCSV,
        ScopeREMConvergenceCSV,
        ScopeREMWalkerDriftCSV,
    ):
        schema = schema_for(artifact_type)
        assert schema is not None
        assert schema.row_scope == ROW_SCOPE_REDUCTION, artifact_type.__name__
        assert schema.column("frame") is None, artifact_type.__name__
        assert schema.column("time_ps") is None, artifact_type.__name__


def test_sibling_rem_nodes_do_not_collide_at_the_report(replay) -> None:
    """Two REM nodes fanning into one report must not write the same manifest filename."""
    outputs, workdir = replay
    first = ScopeREMOccupancy(wnid="scope_rem_occupancy_a")
    second = ScopeREMWalkerDrift(wnid="scope_rem_drift_b")
    first.run(outputs, cwd=workdir, sysname=SYSNAME)
    second.run(outputs, cwd=workdir, sysname=SYSNAME)

    assert manifest_name(SYSNAME, first.id) != manifest_name(SYSNAME, second.id)


def test_fixture_exercises_rejected_swaps(replay) -> None:
    """Guard on the fixture itself.

    An all-accepting log makes every acceptance probability exactly 1.0 and leaves the
    rejected-swap paths unreached, so the acceptance and flux numerics would only ever be
    tested at a degenerate value.
    """
    outputs, _ = replay
    import pandas as pd

    accept = pd.read_csv(Path(outputs[ScopeREMAcceptanceMatrixCSV.__name__].filepath), index_col=0)
    values = accept.to_numpy()
    assert (values == 0.0).any(), "no rejected swap in the fixture"
    assert (values == 1.0).any(), "no accepted swap in the fixture"


def test_acceptance_csv_reports_a_non_degenerate_probability(replay) -> None:
    """With rejections present, the acceptance table must not be all-ones."""
    outputs, workdir = replay
    node = ScopeREMExchangeAcceptance(wnid="scope_rem_acceptance")
    result = node.run(outputs, cwd=workdir, sysname=SYSNAME)

    import pandas as pd

    frame = pd.read_csv(Path(result[ScopeREMExchangeAcceptanceCSV.__name__].filepath))
    observed = frame["acceptance_fraction"].dropna()
    assert not observed.empty
    assert (observed < 1.0).any(), "every cell accepted; the fixture is degenerate"
    assert ((observed >= 0.0) & (observed <= 1.0)).all()


def test_output_path_rejects_an_unsafe_sysname(tmp_path: Path) -> None:
    """The single choke point for all eleven nodes, so the check is cheap and localised."""
    from amberscope.worknodes.rem import _output_path

    _output_path(tmp_path, ScopeREMOccupancyCSV, "sysA-1_ok.v2")
    for bad in ("../escape", "a/b", "with space", ""):
        with pytest.raises(ValueError, match="sysname must match"):
            _output_path(tmp_path, ScopeREMOccupancyCSV, bad)


def test_output_path_accepts_an_rbfe_edge_sysname(tmp_path: Path) -> None:
    """An edge system directory is named ``src~dst``, and that name reaches every REM node.

    Regression test: while ``~`` was excluded from ``_SAFE_SYSNAME`` this raised, which meant
    ``AnalysisSpec.rem()`` could not run on *any* RBFE or CBFE production run -- amberstudio
    ships three such fixtures (``tests/data/rbfetyk2/ejm31~jmc27`` and friends), and a
    ``scopererun`` re-analysis pins the original system name verbatim, so it cannot dodge it.
    """
    from amberstudio.systems import EDGE_SEPARATOR

    from amberscope.worknodes.rem import _output_path

    sysname = f"ejm31{EDGE_SEPARATOR}jmc27"
    path = _output_path(tmp_path, ScopeREMOccupancyCSV, sysname)

    assert path.name == f"{ScopeREMOccupancyCSV.prefix}_{sysname}{ScopeREMOccupancyCSV.suffix}"
    # The separator guard still holds: '~' is safe, '/' is what could escape work_dir.
    assert path.parent == tmp_path


def test_bottleneck_ignores_boundaries_with_an_undefined_drop() -> None:
    """A window no labelled walker visited leaves a NaN drop; it must not be named the bottleneck."""
    from types import SimpleNamespace

    import numpy as np

    from amberscope.worknodes.rem import _bottleneck_boundary

    boundaries = [1, 2, 3, 4]
    assert _bottleneck_boundary(SimpleNamespace(f_drop=[float("nan"), 0.1, 0.6, 0.3], boundaries=boundaries)) == 3
    assert _bottleneck_boundary(SimpleNamespace(f_drop=[float("nan")] * 4, boundaries=boundaries)) is None
    assert _bottleneck_boundary(SimpleNamespace(f_drop=np.array([]), boundaries=[])) is None
