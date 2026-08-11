"""Unit tests for ``ScopeTrialReport``."""

from __future__ import annotations

import csv
from pathlib import Path

import pytest

from amberstudio.artifacts import ArtifactContainer, BatchArtifacts

from tests._workspace_harness import require_plotly

from amberscope.artifacts.analysis import ScopeTrialReportHTML, ScopeTrialSummaryCSV
from amberscope.worknodes import ScopeTrialReport
from amberscope.worknodes.trialcollect import SUMMARY_HEADER
from amberscope.worknodes.trialreport import _trace_label


def _write_summary(directory: Path, sysname: str) -> Path:
    path = directory / f"{ScopeTrialSummaryCSV.prefix}_{sysname}{ScopeTrialSummaryCSV.suffix}"
    rows = []
    for trial in (1, 2):
        for frame in range(3):
            rows.append(
                [
                    "complex",
                    str(trial),
                    "vdw",
                    "0.20000",
                    "ligand-rmsd",
                    str(frame),
                    f"{frame * 10.0:.1f}",
                    f"{trial + frame:.6f}",
                ]
            )
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(list(SUMMARY_HEADER))
        writer.writerows(rows)
    return path


@pytest.mark.parametrize(
    "args, expected",
    [
        (("complex", "1", "vdw", "0.20000"), "complex / t1 / vdw / λ=0.20000"),
        (("binder", "2", "", ""), "binder / t2"),
        (("", "", "", ""), "unlabeled"),
    ],
)
def test_trace_label(args: tuple, expected: str) -> None:
    assert _trace_label(*args) == expected


def test_report_rejects_a_bad_label() -> None:
    require_plotly()
    with pytest.raises(ValueError, match="label"):
        ScopeTrialReport(wnid="scope_trial_report", label="bad label!")


def test_report_rejects_a_tiny_downsample_budget() -> None:
    require_plotly()
    with pytest.raises(ValueError, match="max_points_per_trace"):
        ScopeTrialReport(wnid="scope_trial_report", max_points_per_trace=1)


def test_report_filename_honours_the_label() -> None:
    require_plotly()
    assert ScopeTrialReport._html_filename(None) == "scope-trial-report.html"
    assert ScopeTrialReport._html_filename("rmsd") == "scope-trial-report_rmsd.html"


def test_report_renders_one_html_with_per_trial_traces(tmp_path: Path) -> None:
    require_plotly()
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    summary = _write_summary(data_dir, "sys1")

    batch = BatchArtifacts(
        _id="batch",
        data={"sys1": ArtifactContainer("sys1", [ScopeTrialSummaryCSV(summary)])},
    )
    node = ScopeTrialReport(wnid="scope_trial_report", skippable=False)
    result = node.run(batch, cwd=tmp_path, systems={"sys1": tmp_path})

    artifact = result["sys1"][ScopeTrialReportHTML.__name__]
    html_path = Path(artifact.filepath)
    assert html_path.exists()

    text = html_path.read_text(encoding="utf-8")
    assert "Trial Analysis Report" in text
    assert "sys1" in text
    assert "t1" in text and "t2" in text
    # Self-contained: the plotly bundle is inlined, not pulled from a CDN.
    assert '<script src="https://cdn.plot.ly' not in text
    assert len(text) > 500_000, "expected the inlined plotly bundle"


def test_report_titles_and_axes_come_from_the_schema_registry(tmp_path: Path) -> None:
    """Axis labels and units are declared once, not spelled out per plot.

    The y-axis used to be the raw metric name, so a plot of
    ``protein-ligand-hbonds:count`` was labelled with that string and carried no
    unit at all. Both now come from ``amberscope.analysis.schema``.
    """
    require_plotly()
    data_dir = tmp_path / "data"
    data_dir.mkdir()

    path = data_dir / f"{ScopeTrialSummaryCSV.prefix}_sys1{ScopeTrialSummaryCSV.suffix}"
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(list(SUMMARY_HEADER))
        for frame in range(3):
            writer.writerow(
                [
                    "complex",
                    "1",
                    "vdw",
                    "0.20000",
                    "protein-ligand-hbonds:count",
                    str(frame),
                    f"{frame * 10.0:.1f}",
                    "2.000000",
                ]
            )

    batch = BatchArtifacts(
        _id="batch",
        data={"sys1": ArtifactContainer("sys1", [ScopeTrialSummaryCSV(path)])},
    )
    node = ScopeTrialReport(wnid="scope_trial_report", skippable=False)
    node.run(batch, cwd=tmp_path, systems={"sys1": tmp_path})

    text = Path(node.work_dir, node._html_filename(None)).read_text(encoding="utf-8")
    assert "Hydrogen bonds" in text
    assert "Hydrogen bonds (count)" in text


def test_metric_titles_cover_every_metric_the_collector_can_emit() -> None:
    """The two consumers read the same registry, so labels can never drift.

    A metric name built by the collector and a title looked up by the report are
    both ``metric_name(prefix, metric)`` over ``SCHEMAS``; this asserts the two
    really do line up rather than agreeing by coincidence.
    """
    from amberscope.analysis import SCHEMAS, metric_name
    from amberscope.worknodes.trialreport import _METRIC_TITLES

    for artifact_type, schema in SCHEMAS.items():
        prefix = getattr(artifact_type, "prefix", artifact_type.__name__)
        for metric in schema.metrics:
            assert metric_name(prefix, metric) in _METRIC_TITLES


def test_starved_report_logs_an_error_and_writes_a_valid_empty_html(tmp_path: Path, caplog) -> None:
    """A batch with no `ScopeTrialSummaryCSV` input must degrade, not raise.

    This is the finish-line node of a long free-energy run and
    `BaseScheduler._run_batch_node` wraps it in no try/except, so raising here would
    tear down `pipeline.launch()` after the science had already been computed. It
    must instead log an error and still write a valid, explicitly empty report.
    """
    require_plotly()
    import logging

    empty_batch = BatchArtifacts(_id="batch", data={})
    node = ScopeTrialReport(wnid="scope_trial_report", skippable=False)

    with caplog.at_level(logging.ERROR):
        result = node.run(empty_batch, cwd=tmp_path, systems={})

    assert any("no" in record.message.lower() for record in caplog.records), (
        "expected an ERROR log about the starved batch"
    )
    # No system means `fill_output_artifacts` (one artifact per input system)
    # legitimately produces an empty `BatchArtifacts` -- but the run itself did not raise.
    assert isinstance(result, BatchArtifacts)
    assert result.id == "scope_trial_report"
    assert dict(result) == {}

    # The HTML *file* is still written -- self-explanatory, not merely absent.
    html_path = Path(node.work_dir, node._html_filename(None))
    assert html_path.exists()
    text = html_path.read_text(encoding="utf-8")
    assert "No analysis data" in text
    assert "<!DOCTYPE html>" in text


def test_starved_report_with_one_gated_out_system_still_renders(tmp_path: Path) -> None:
    """A system present in the batch but contributing no `ScopeTrialSummaryCSV`
    (e.g. every predecessor analysis node was gated out or failed) must still
    produce a report entry for that system, with the "no analysis data" notice."""
    require_plotly()
    batch = BatchArtifacts(_id="batch", data={"sys1": ArtifactContainer("sys1", [])})
    node = ScopeTrialReport(wnid="scope_trial_report", skippable=False)

    result = node.run(batch, cwd=tmp_path, systems={"sys1": tmp_path})

    assert list(result.keys()) == ["sys1"]
    artifact = result["sys1"][ScopeTrialReportHTML.__name__]
    text = Path(artifact.filepath).read_text(encoding="utf-8")
    assert "No analysis data" in text


# ------------------------------------------------------------- analysis labels


def _write_two_ligand_summary(directory: Path, sysname: str) -> Path:
    """One trial, one window, two ligands: identical provenance, distinct metrics."""
    path = directory / f"{ScopeTrialSummaryCSV.prefix}_{sysname}{ScopeTrialSummaryCSV.suffix}"
    rows = []
    for label, offset in (("lig1", 1.0), ("lig2", 5.0)):
        for frame in range(3):
            rows.append(
                [
                    "complex",
                    "1",
                    "vdw",
                    "0.20000",
                    f"ligand-rmsd@{label}",
                    str(frame),
                    f"{frame * 10.0:.1f}",
                    f"{offset + frame:.6f}",
                ]
            )
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(list(SUMMARY_HEADER))
        writer.writerows(rows)
    return path


@pytest.mark.parametrize(
    "args, expected",
    [
        (("complex", "1", "vdw", "0.20000", "lig1"), "complex / t1 / vdw / λ=0.20000 / lig1"),
        (("binder", "2", "", "", "lig2"), "binder / t2 / lig2"),
        (("", "", "", "", "lig1"), "lig1"),
        (("complex", "1", "vdw", "0.20000", ""), "complex / t1 / vdw / λ=0.20000"),
    ],
)
def test_trace_label_carries_the_analysis_label(args: tuple, expected: str) -> None:
    assert _trace_label(*args) == expected


def test_labeled_metrics_group_onto_one_card_as_separate_traces(tmp_path: Path) -> None:
    """Two ligands share the "Ligand RMSD" card, with one trace each.

    Grouping on the labeled name would give two cards, each titled with a raw
    ``ligand-rmsd@lig1`` string that ``_METRIC_TITLES`` cannot resolve; grouping on
    the base name without moving the label into the trace would merge both series
    into a single interleaved zig-zag. The split does both halves at once.
    """
    node = ScopeTrialReport(wnid="scope_trial_report", skippable=False)
    rows = [
        {
            "env": "complex",
            "trial": "1",
            "stage": "vdw",
            "lambda": "0.20000",
            "metric": f"ligand-rmsd@{label}",
            "frame": str(frame),
            "time_ps": f"{frame * 10.0:.1f}",
            "value": f"{offset + frame:.6f}",
        }
        for label, offset in (("lig1", 1.0), ("lig2", 5.0))
        for frame in range(3)
    ]

    grouped = node._group_traces(rows)

    assert set(grouped) == {"ligand-rmsd"}, "one card, keyed by the declared metric name"
    assert set(grouped["ligand-rmsd"]) == {
        "complex / t1 / vdw / λ=0.20000 / lig1",
        "complex / t1 / vdw / λ=0.20000 / lig2",
    }
    lig1_xs, lig1_ys = grouped["ligand-rmsd"]["complex / t1 / vdw / λ=0.20000 / lig1"]
    assert lig1_xs == [0.0, 10.0, 20.0]
    assert lig1_ys == [1.0, 2.0, 3.0]


def test_a_labeled_metric_still_gets_its_schema_title(tmp_path: Path) -> None:
    """The card title must survive the label, not fall back to the raw name."""
    require_plotly()
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    summary = _write_two_ligand_summary(data_dir, "sys1")

    batch = BatchArtifacts(
        _id="batch",
        data={"sys1": ArtifactContainer("sys1", [ScopeTrialSummaryCSV(summary)])},
    )
    node = ScopeTrialReport(wnid="scope_trial_report", skippable=False)
    node.run(batch, cwd=tmp_path, systems={"sys1": tmp_path})

    text = Path(node.work_dir, node._html_filename(None)).read_text(encoding="utf-8")
    assert "Ligand RMSD" in text
    assert "ligand-rmsd@lig1" not in text, "the raw labeled metric must not leak into a title or axis"
    assert "lig1" in text and "lig2" in text, "but both labels must appear, in the legend"
