"""Unit tests for ``Watpocket``'s CSV column contract.

The point of these tests is the ``time_ps`` column. Without it a watpocket CSV
is a table nobody can aggregate: ``ScopeTrialCollector`` only consumes CSVs that
carry a frame axis, and ``AnalysisHTMLReport`` has to fall back to plotting
against frame index. Structure mode writes the canonical header directly;
trajectory mode has to normalize the external ``watpocket`` package's output
onto it after the call.
"""

from __future__ import annotations

import csv
from importlib.util import find_spec
from pathlib import Path
from types import SimpleNamespace

import pytest

from amberscope.analysis import schema_for
from amberscope.artifacts.analysis import WatpocketCSVFile
from amberscope.worknodes.watpocket import WATPOCKET_CSV_HEADER, Watpocket

pytestmark = pytest.mark.skipif(find_spec("watpocket") is None, reason="watpocket is not installed")


class _FakeTimestep:
    def __init__(self, frame: int, time: float) -> None:
        self.frame = frame
        self.time = time


class _FakeUniverse:
    """Just enough of ``mda.Universe`` for the frame -> time mapping."""

    def __init__(self, times: dict[int, float]) -> None:
        self.trajectory = [_FakeTimestep(frame, time) for frame, time in times.items()]


def _bare_node() -> Watpocket:
    """A ``Watpocket`` without running ``__init__``.

    ``__init__`` validates the optional dependency and the residue selection,
    neither of which is under test here.
    """
    node = object.__new__(Watpocket)
    node.node_logger = SimpleNamespace(
        info=lambda *_a, **_k: None,
        warning=lambda *_a, **_k: None,
        error=lambda *_a, **_k: None,
        debug=lambda *_a, **_k: None,
    )
    return node


def _read(path: Path) -> tuple[list[str], list[dict[str, str]]]:
    with path.open(newline="", encoding="utf-8") as handle:
        reader = csv.DictReader(handle)
        return list(reader.fieldnames or []), [dict(row) for row in reader]


def test_structure_mode_writes_the_canonical_header(tmp_path: Path) -> None:
    out_csv = tmp_path / "watpocket_sys.csv"

    Watpocket._write_structure_csv(out_csv, [10, 11, 12])

    header, rows = _read(out_csv)
    assert header == list(WATPOCKET_CSV_HEADER)
    assert len(rows) == 1
    assert rows[0]["frame"] == "0"
    assert rows[0]["time_ps"] == "0.0"
    assert rows[0]["water_count"] == "3"
    assert rows[0]["water_resids"] == "10 11 12"


def test_structure_mode_csv_is_collectable_as_a_trial_metric(tmp_path: Path) -> None:
    """The header must line up with what the schema registry declares.

    This is the join between the two halves of the fix: watpocket writes
    ``water_count``, and ``SCHEMAS`` declares ``water_count`` as its metric. A
    rename on either side breaks pocket hydration as a trial metric silently,
    so assert they agree.
    """
    out_csv = tmp_path / "watpocket_sys.csv"
    Watpocket._write_structure_csv(out_csv, [10, 11])
    header, _rows = _read(out_csv)

    schema = schema_for(WatpocketCSVFile)
    assert schema is not None
    assert {"frame", "time_ps"}.issubset(header)
    for metric in schema.metrics:
        assert metric.column in header


def test_trajectory_mode_normalization_adds_times_and_renames_columns(tmp_path: Path) -> None:
    """The external package's CSV is rewritten onto the canonical header."""
    out_csv = tmp_path / "watpocket_sys.csv"
    with out_csv.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(["frame", "resnums", "total_count"])
        writer.writerow([0, "10 11", 2])
        writer.writerow([1, "10 11 12", 3])

    _bare_node()._normalize_trajectory_csv(out_csv, _FakeUniverse({0: 0.0, 1: 20.0}))

    header, rows = _read(out_csv)
    assert header[:2] == ["frame", "time_ps"]
    assert set(header) == set(WATPOCKET_CSV_HEADER)
    assert [row["time_ps"] for row in rows] == ["0.0", "20.0"]
    assert [row["water_count"] for row in rows] == ["2", "3"]
    assert [row["water_resids"] for row in rows] == ["10 11", "10 11 12"]


def test_trajectory_mode_normalization_leaves_an_unrecognizable_csv_alone(tmp_path: Path) -> None:
    """A CSV with no ``frame`` column is still a valid analysis output.

    It just cannot become a trial metric. Normalization is not allowed to fail
    the node over it -- watpocket has already done its work by this point.
    """
    out_csv = tmp_path / "watpocket_sys.csv"
    original = "pocket,volume\nA,12.5\n"
    out_csv.write_text(original, encoding="utf-8")

    _bare_node()._normalize_trajectory_csv(out_csv, _FakeUniverse({0: 0.0}))

    assert out_csv.read_text(encoding="utf-8") == original


def test_trajectory_mode_normalization_tolerates_an_unmapped_frame(tmp_path: Path) -> None:
    """A frame the trajectory does not carry gets an empty time, not a crash."""
    out_csv = tmp_path / "watpocket_sys.csv"
    with out_csv.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(["frame", "resnums", "total_count"])
        writer.writerow([0, "10", 1])
        writer.writerow([99, "10 11", 2])

    _bare_node()._normalize_trajectory_csv(out_csv, _FakeUniverse({0: 0.0}))

    _header, rows = _read(out_csv)
    assert rows[0]["time_ps"] == "0.0"
    assert rows[1]["time_ps"] == ""
