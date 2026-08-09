"""Replica-exchange plotting and the wide-matrix dialect.

The generic guards in ``test_plot.py`` already assert that every plotter is registered,
returns figures rather than HTML, and has a fixture.  What is pinned here is the
behaviour specific to this family, all of which is a judgement call that a refactor could
quietly reverse:

* the wide-matrix dialect is **not** the ProLIF one, and reading a single-header matrix
  the ProLIF way silently yields ``None`` rather than an error;
* under-sampled acceptance cells are blanked, not drawn pale;
* the drift colour scale ignores the reflecting endpoints, which can only drift one way.
"""

from __future__ import annotations

import sys
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from _workspace_harness import require_plotly  # noqa: E402

from amberscope.analysis import load, plot  # noqa: E402
from amberscope.analysis.schema import (  # noqa: E402
    DIALECT_PROLIF_WIDE,
    SCHEMAS,
    DIALECT_WIDE_MATRIX,
    ROW_SCOPE_REDUCTION,
    schema_for,
)
from amberscope.artifacts.analysis import (  # noqa: E402
    ScopeREMAcceptanceMatrixCSV,
    ScopeREMExchangeAcceptanceCSV,
    ScopeREMOccupancyCSV,
    ScopeREMWalkerDriftCSV,
    ScopeREMWalkerTrajectoryCSV,
)

SYSNAME = "sys"


def _path(directory: Path, artifact_type: type) -> Path:
    """Return a filename the artifact registry resolves back to ``artifact_type``."""
    prefix = getattr(artifact_type, "prefix")
    suffix = getattr(artifact_type, "suffix")
    return directory / f"{prefix}_{SYSNAME}{suffix}"


def _write_walker_trajectory(directory: Path) -> Path:
    """A wide matrix: index ``exchange``, one column per walker."""
    path = _path(directory, ScopeREMWalkerTrajectoryCSV)
    frame = pd.DataFrame(
        [[1, 2, 3, 4], [2, 1, 4, 3], [3, 1, 4, 2]],
        columns=["walker_1", "walker_2", "walker_3", "walker_4"],
    )
    frame.index.name = "exchange"
    frame.to_csv(path)
    return path


# ------------------------------------------------------------------- the dialect


def test_the_two_wide_matrices_declare_the_wide_matrix_dialect() -> None:
    """They are wide, but they are not ProLIF-wide, and the distinction is load-bearing."""
    for artifact_type in (ScopeREMWalkerTrajectoryCSV, ScopeREMAcceptanceMatrixCSV):
        schema = schema_for(artifact_type)
        assert schema is not None
        assert schema.dialect == DIALECT_WIDE_MATRIX
        assert schema.dialect != DIALECT_PROLIF_WIDE
        assert schema.row_scope == ROW_SCOPE_REDUCTION
        # No fixed column set: the columns are this run's ladder, so the dialect carries
        # the meaning. Declaring metrics here would demand a plotter for the raw replay.
        assert schema.columns == ()
        assert schema.metrics == ()


def test_read_table_parses_a_single_header_wide_matrix(tmp_path: Path) -> None:
    path = _write_walker_trajectory(tmp_path)
    frame = load.read_table(path, ScopeREMWalkerTrajectoryCSV)

    assert frame is not None
    assert list(frame.columns) == ["walker_1", "walker_2", "walker_3", "walker_4"]
    assert frame.index.name == "exchange"
    assert frame.iloc[2].tolist() == [3, 1, 4, 2]


def test_reading_a_wide_matrix_the_prolif_way_returns_silently_wrong_data(tmp_path: Path) -> None:
    """Why the new dialect exists, asserted rather than left in a comment.

    The ProLIF reader does **not** raise on a single-header matrix, so the surrounding
    ``except`` never fires and no ``None`` is returned. It succeeds, consuming the leading
    data rows as extra header levels, and hands back a MultiIndex frame with those rows
    gone. Silently wrong data is a worse failure than ``None``, and it is what a shared
    dialect would have produced.
    """
    path = _write_walker_trajectory(tmp_path)

    # The raw pandas behaviour: parses, does not raise, loses rows.
    prolif_style = pd.read_csv(path, header=[0, 1, 2, 3], index_col=0)
    assert isinstance(prolif_style.columns, pd.MultiIndex)
    assert len(prolif_style) < 3

    # And the real path through `read_table`, with the schema forced to the ProLIF dialect,
    # so a future change to that branch or to the `except` is caught here.
    with patch.dict(
        SCHEMAS,
        {ScopeREMWalkerTrajectoryCSV: replace(SCHEMAS[ScopeREMWalkerTrajectoryCSV], dialect=DIALECT_PROLIF_WIDE)},
    ):
        wrong = load.read_table(path, ScopeREMWalkerTrajectoryCSV)
    # Either a garbage frame or None -- what must NOT happen is a correct 3-row read.
    assert wrong is None or len(wrong) < 3

    # The declared dialect gets it right.
    correct = load.read_table(path, ScopeREMWalkerTrajectoryCSV)
    assert correct is not None and len(correct) == 3


def test_the_raw_replay_matrices_have_no_plotter() -> None:
    """They declare no metrics, so the coverage guard does not demand one.

    Every REM chart is derived from these by a work node; drawing the replay itself would
    be a heatmap of window indices, which says nothing.
    """
    assert plot.plotter_for(ScopeREMWalkerTrajectoryCSV) is None
    assert plot.plotter_for(ScopeREMAcceptanceMatrixCSV) is None


# ------------------------------------------------------------------- the plotters


def test_ridgeline_stacks_one_trace_per_group() -> None:
    require_plotly()
    frame = pd.DataFrame(
        [
            {"start_window": start, "window": window, "occupancy_fraction": 0.25}
            for start in (1, 2, 3)
            for window in (1, 2, 3)
        ]
    )
    figure = plot.ridgeline(frame, group="start_window", x="window", y="occupancy_fraction")

    # Two traces per group: an invisible baseline, then the curve filling down to it.
    ridges = [t for t in figure.data if t.name]
    assert len(ridges) == 3
    assert [t.name for t in ridges] == ["1", "2", "3"]
    # Offset, not overplotted: each row sits above the previous one.
    baselines = [min(t.y) for t in ridges]
    assert baselines == sorted(baselines)
    assert baselines[0] < baselines[-1]


def test_ridgeline_fills_each_curve_to_its_own_baseline() -> None:
    """Not to the previous ridge, which would shade the difference between two profiles.

    With `fill="tonexty"` against the preceding *ridge*, the visible area under row k is
    profile k minus profile k-1. Every ridge therefore gets its own flat baseline trace
    immediately before it.
    """
    require_plotly()
    frame = pd.DataFrame([{"g": g, "x": x, "y": 0.1 * g} for g in (1, 2, 3) for x in (1, 2, 3)])
    figure = plot.ridgeline(frame, group="g", x="x", y="y")

    assert len(figure.data) == 6, "one baseline + one curve per group"
    for index in range(0, 6, 2):
        baseline, curve = figure.data[index], figure.data[index + 1]
        assert baseline.showlegend is False and baseline.name is None
        assert len(set(baseline.y)) == 1, "the baseline is flat"
        assert curve.fill == "tonexty"
        # The curve fills down to its *own* flat baseline, not to the previous curve.
        assert min(curve.y) >= baseline.y[0]


def test_ridgeline_reports_a_missing_column_instead_of_raising() -> None:
    """Every primitive degrades to an empty figure; a gap in a report is not an error."""
    require_plotly()
    figure = plot.ridgeline(pd.DataFrame({"a": [1]}), group="g", x="a", y="b")
    assert len(figure.data) == 0


def test_acceptance_plot_blanks_under_sampled_cells() -> None:
    """A probability off two attempts is noise and must not be drawn beside one off 2000."""
    require_plotly()
    frame = pd.DataFrame(
        [
            {"walker": 1, "window": 1, "attempts_count": 2, "acceptance_fraction": 1.0},
            {"walker": 1, "window": 2, "attempts_count": 500, "acceptance_fraction": 0.5},
            {"walker": 2, "window": 1, "attempts_count": 500, "acceptance_fraction": 0.4},
            {"walker": 2, "window": 2, "attempts_count": 500, "acceptance_fraction": 0.6},
        ]
    )
    figure = plot._rem_acceptance_plot(frame, min_attempts=10)
    values = [value for row in figure.data[0].z for value in row]

    assert any(value != value for value in values), "the 2-attempt cell should be NaN"
    assert 0.5 in values and 0.4 in values and 0.6 in values
    # The caller's own input is not mutated.
    assert frame.loc[0, "acceptance_fraction"] == 1.0


def test_drift_colour_scale_ignores_the_reflecting_endpoints() -> None:
    """Endpoints can only drift one way, so letting them set the range hides the interior.

    Window 1 has nowhere to fall to and the top window nowhere to climb to, so their drift
    is extreme by construction. Scaling to them washes every interior cell to white --
    which is precisely the structure the plot exists to show.
    """
    require_plotly()
    rows = []
    for walker in (1, 2, 3):
        for window in (1, 2, 3):
            # Huge one-way drift at the endpoints, small real structure in the interior.
            drift = 50.0 if window == 1 else (-50.0 if window == 3 else 0.2)
            rows.append(
                {
                    "walker": walker,
                    "window": window,
                    "drift_per_attempt": drift,
                    "residence_count": 100,
                }
            )
    figure = plot._rem_walker_drift_plot(pd.DataFrame(rows))

    assert figure.data[0].zmax == pytest.approx(0.2)
    assert figure.data[0].zmin == pytest.approx(-0.2)

    # And the endpoints are excluded outright, not drawn clipped: a cell rendered at the
    # extreme colour reads as "maximally drifting" rather than "out of range". The title
    # says so, so the narrower x-axis cannot be mistaken for missing data.
    assert [str(w) for w in figure.data[0].x] == ["2"], "only interior windows are drawn"
    assert "endpoints excluded" in figure.layout.title.text


def test_drift_plot_blanks_cells_below_the_residence_floor() -> None:
    require_plotly()
    # Four windows, so two survive the endpoint exclusion. Walker 1 must keep at least one
    # real value alongside its sub-threshold cell, or `pivot_table` drops the whole row as
    # all-NaN and there is no blanked cell left to assert on.
    frame = pd.DataFrame(
        [
            {
                "walker": walker,
                "window": window,
                "drift_per_attempt": 0.1,
                "residence_count": 1 if (walker, window) == (1, 2) else 100,
            }
            for walker in (1, 2, 3)
            for window in (1, 2, 3, 4)
        ]
    )
    figure = plot._rem_walker_drift_plot(frame, min_residence=10)
    values = [value for row in figure.data[0].z for value in row]
    assert any(value != value for value in values), "the 1-residence cell should be NaN"


def test_replica_flow_plot_draws_the_ideal_linear_reference() -> None:
    """``f_up`` alone does not say where the bottleneck is; the gap to linearity does."""
    require_plotly()
    frame = pd.DataFrame(
        [
            {"window": 1, "f_up_fraction": 1.0, "optimal_density": 1.0},
            {"window": 2, "f_up_fraction": 0.9, "optimal_density": 0.5},
            {"window": 3, "f_up_fraction": 0.1, "optimal_density": 2.0},
            {"window": 4, "f_up_fraction": 0.0, "optimal_density": 0.5},
        ]
    )
    figures = plot._rem_replica_flow_plots(frame)

    assert len(figures) == 2
    names = [trace.name for trace in figures[0].data]
    assert "ideal (linear)" in names


def test_flux_plot_does_not_draw_net_flux() -> None:
    """Net flux is identically zero by construction -- a check, not a chart."""
    require_plotly()
    frame = pd.DataFrame(
        [
            {
                "window": window,
                "k_up_per_attempt": 0.3,
                "k_down_per_attempt": 0.25,
                "gross_flux_per_attempt": 0.6,
                "net_flux_per_attempt": 0.0,
            }
            for window in (1, 2, 3)
        ]
    )
    figures = plot._rem_flux_plots(frame)
    titles = [figure.layout.title.text for figure in figures]

    assert len(figures) == 3
    assert not any(title and "Net" in title for title in titles)


def test_occupancy_and_convergence_plotters_are_reachable_through_the_public_api(tmp_path: Path) -> None:
    """`for_artifact` resolves by filename, so the prefixes must round-trip."""
    require_plotly()
    path = _path(tmp_path, ScopeREMOccupancyCSV)
    pd.DataFrame(
        [{"start_window": start, "window": window, "occupancy_fraction": 0.5} for start in (1, 2) for window in (1, 2)]
    ).to_csv(path, index=False)

    figure = plot.for_artifact(path)
    assert figure is not None
    assert plot.plotter_for(ScopeREMWalkerDriftCSV) is not None
    assert plot.plotter_for(ScopeREMExchangeAcceptanceCSV) is not None
