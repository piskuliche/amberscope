"""The output contract, asserted end to end.

The load-bearing test in this module is
:func:`test_read_series_is_identical_across_dialects_and_row_scopes`: an RMSD
``.dat``, a frame-dense watpocket CSV and a *sparse* H-bond event table, all
over the same frame axis, must come back from :func:`read_series` with the same
column names and the same dtypes.  That is the property the whole
analysis-output-contract plan exists to provide -- without it, every consumer
keeps re-deriving per-producer parsing and they keep disagreeing.

The two invariants that ride along:

* invariant 10 -- the event table is **zero-filled** on frames with no event.
* invariant 11 -- :func:`read_detail` leaves those same frames ``NaN``, never
  ``0``: a frame with no H-bond has no H-bond distance.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path

import pandas as pd
import pytest

from amberstudio.artifacts.analysis import (
    LigandRMSDDataFile,
    ProteinLigandHBondCSVFile,
)

from amberscope.analysis.frames import frame_index
from amberscope.analysis.load import (
    OutputRef,
    discover,
    read_detail,
    read_directory,
    read_series,
    read_table,
    ref_for,
)
from amberscope.analysis.schema import (
    DIALECT_PROLIF_WIDE,
    ROW_SCOPE_EVENT,
    analysis_label_for,
    split_labeled_metric,
)
from amberscope.artifacts.analysis import (
    ContactBarcodePlotPNG,
    ContactFrequencySummaryCSVFile,
    ProLIFContactsCSVFile,
    WatpocketCSVFile,
)

#: Six frames at 10 ps spacing.  Frames 2 and 4 deliberately have no H-bond, so
#: the sparse event table is genuinely sparse over this axis.
FRAMES: tuple[int, ...] = (0, 1, 2, 3, 4, 5)
TIMES: tuple[float, ...] = tuple(10.0 * f for f in FRAMES)
HBOND_FRAMES: tuple[int, ...] = (0, 1, 3, 5)
EMPTY_FRAMES: tuple[int, ...] = (2, 4)


# --------------------------------------------------------------------- writers


def write_rmsd_dat(directory: Path, name: str = "ligand-rmsd_sys.dat") -> Path:
    """A ``#``-commented, whitespace-separated ``frame time_ps value`` series."""
    path = directory / name
    lines = ["# frame time_ps rmsd"]
    lines += [f"{frame} {time:.1f} {1.0 + 0.1 * frame:.4f}" for frame, time in zip(FRAMES, TIMES)]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def write_watpocket_csv(directory: Path, name: str = "watpocket_sys.csv") -> Path:
    """A frame-dense CSV: one row per frame, ``water_count`` defined on all of them."""
    path = directory / name
    pd.DataFrame(
        {
            "frame": FRAMES,
            "time_ps": TIMES,
            "water_count": [4, 5, 3, 6, 2, 4],
            "water_resids": ["1 2 3 4", "1 2 3 4 5", "1 2 3", "1 2 3 4 5 6", "1 2", "1 2 3 4"],
        }
    ).to_csv(path, index=False)
    return path


def write_hbond_csv(directory: Path, name: str = "protein-ligand-hbonds_sys.csv") -> Path:
    """A *sparse* event table: no row at all for frames 2 and 4."""
    path = directory / name
    rows = []
    for frame in HBOND_FRAMES:
        # Frame 3 carries two events, so the count is not merely 0/1.
        for offset in range(2 if frame == 3 else 1):
            rows.append(
                {
                    "frame": frame,
                    "time_ps": 10.0 * frame,
                    "distance_angstrom": 2.8 + 0.1 * offset,
                    "angle_deg": 160.0 + offset,
                    "donor_index": 10 + offset,
                    "donor_resid": 42,
                    "hydrogen_index": 11 + offset,
                    "hydrogen_resid": 42,
                    "acceptor_index": 99,
                    "acceptor_resid": 7,
                }
            )
    pd.DataFrame(rows).to_csv(path, index=False)
    return path


def write_prolif_wide_csv(directory: Path, name: str = "prolif-contacts_sys.csv") -> Path:
    """ProLIF's wide boolean matrix with its four-level MultiIndex header."""
    path = directory / name
    columns = pd.MultiIndex.from_tuples(
        [
            ("LIG1", "TYR42.A", "Hydrophobic", "C1-CZ"),
            ("LIG1", "ASP7.A", "HBAcceptor", "O1-N"),
        ],
        names=["ligand", "protein", "interaction", "atoms"],
    )
    frame = pd.DataFrame(
        [[True, False], [True, True], [False, False], [True, True], [False, False], [True, False]],
        index=pd.Index(FRAMES, name="Frame"),
        columns=columns,
    )
    frame.to_csv(path)
    return path


def write_contact_frequency_csv(directory: Path, name: str = "contact-frequency-summary_sys.csv") -> Path:
    """A reduction: already averaged over frames, so it carries no time axis."""
    path = directory / name
    pd.DataFrame(
        {
            "ligand": ["LIG1", "LIG1"],
            "protein": ["TYR42.A", "ASP7.A"],
            "interaction": ["Hydrophobic", "HBAcceptor"],
            "atoms": ["C1-CZ", "O1-N"],
            "contact_label": ["TYR42.A Hydrophobic", "ASP7.A HBAcceptor"],
            "n_frames": [4, 2],
            "occupancy_fraction": [0.6667, 0.3333],
            "occupancy_percent": [66.67, 33.33],
        }
    ).to_csv(path, index=False)
    return path


def write_barcode_png(directory: Path, name: str = "contact-barcode_sys.png") -> Path:
    """An opaque artifact: a real PNG header, and nothing tabular about it."""
    path = directory / name
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 32)
    return path


@pytest.fixture
def outputs(tmp_path: Path) -> Path:
    """A directory holding one of every dialect and row scope."""
    write_rmsd_dat(tmp_path)
    write_watpocket_csv(tmp_path)
    write_hbond_csv(tmp_path)
    write_prolif_wide_csv(tmp_path)
    write_contact_frequency_csv(tmp_path)
    write_barcode_png(tmp_path)
    return tmp_path


# ------------------------------------------------------------- the contract


def test_read_series_is_identical_across_dialects_and_row_scopes(outputs: Path) -> None:
    """Three producers, three dialects, two row scopes -- one identical contract.

    This is the assertion the plan exists for.  If it ever fails, a consumer
    somewhere has to grow a per-producer branch again.
    """
    rmsd_path = outputs / "ligand-rmsd_sys.dat"
    watpocket_path = outputs / "watpocket_sys.csv"
    hbond_path = outputs / "protein-ligand-hbonds_sys.csv"

    axis = frame_index(read_table(rmsd_path))
    assert axis is not None

    rmsd = read_series(rmsd_path)
    watpocket = read_series(watpocket_path, index=axis)
    hbonds = read_series(hbond_path, index=axis)
    assert rmsd is not None and watpocket is not None and hbonds is not None

    expected = ["frame", "time_ps", "metric", "value"]
    for series in (rmsd, watpocket, hbonds):
        assert list(series.columns) == expected

    reference = rmsd.dtypes
    for series in (watpocket, hbonds):
        assert series.dtypes.to_dict() == reference.to_dict()

    # Same frame axis, in the same order, for all three.
    for series in (rmsd, watpocket, hbonds):
        assert series["frame"].tolist() == list(FRAMES)
        assert series["time_ps"].tolist() == list(TIMES)

    # The metric column identifies the source without the caller tracking it.
    assert rmsd["metric"].unique().tolist() == ["ligand-rmsd"]
    assert watpocket["metric"].unique().tolist() == ["watpocket:water_count"]
    assert hbonds["metric"].unique().tolist() == ["protein-ligand-hbonds:count"]


def test_event_series_zero_fills_frames_with_no_event(outputs: Path) -> None:
    """Invariant 10: a frame in which nothing happened contributes ``0``."""
    axis = frame_index(read_table(outputs / "ligand-rmsd_sys.dat"))
    hbonds = read_series(outputs / "protein-ligand-hbonds_sys.csv", index=axis)
    assert hbonds is not None

    counts = dict(zip(hbonds["frame"].tolist(), hbonds["value"].tolist()))
    assert counts == {0: 1.0, 1: 1.0, 2: 0.0, 3: 2.0, 4: 0.0, 5: 1.0}
    for frame in EMPTY_FRAMES:
        assert counts[frame] == 0.0
        assert not pd.isna(counts[frame])

    # And the mean is over frames, not over events: 4 events / 6 frames.
    assert hbonds["value"].mean() == pytest.approx(5 / 6)


def test_read_detail_leaves_empty_frames_nan_not_zero(outputs: Path) -> None:
    """Invariant 11: no H-bond means no distance, not a distance of zero."""
    axis = frame_index(read_table(outputs / "ligand-rmsd_sys.dat"))
    detail = read_detail(outputs / "protein-ligand-hbonds_sys.csv", "distance_angstrom", index=axis)
    assert detail is not None

    assert list(detail.columns) == ["frame", "time_ps", "distance_angstrom"]
    assert detail["frame"].tolist() == list(FRAMES)

    by_frame = dict(zip(detail["frame"].tolist(), detail["distance_angstrom"].tolist()))
    for frame in EMPTY_FRAMES:
        assert pd.isna(by_frame[frame]), "a frame with no H-bond must not report a distance of 0"
    assert by_frame[0] == pytest.approx(2.8)
    assert by_frame[3] == pytest.approx(2.85)  # mean of 2.8 and 2.9

    assert detail.attrs["unit"] == "angstrom"
    assert detail.attrs["label"] == "H-bond distance"


def test_read_detail_reduction_is_configurable(outputs: Path) -> None:
    axis = frame_index(read_table(outputs / "ligand-rmsd_sys.dat"))
    detail = read_detail(outputs / "protein-ligand-hbonds_sys.csv", "distance_angstrom", index=axis, how="max")
    assert detail is not None
    by_frame = dict(zip(detail["frame"].tolist(), detail["distance_angstrom"].tolist()))
    assert by_frame[3] == pytest.approx(2.9)


# ------------------------------------------------------------------ read_table


def test_read_table_round_trips_the_whitespace_dat_dialect(outputs: Path) -> None:
    table = read_table(outputs / "ligand-rmsd_sys.dat")
    assert table is not None
    assert list(table.columns) == ["frame", "time_ps", "value"], "the declared column name, not '_value'"
    assert table["frame"].tolist() == list(FRAMES)
    assert table["value"].iloc[0] == pytest.approx(1.0)
    assert table.attrs["artifact"] == "LigandRMSDDataFile"
    assert table.attrs["dialect"] == "dat"
    assert table.attrs["row_scope"] == "frame"
    assert table.attrs["units"]["value"] == "angstrom"
    assert table.attrs["units"]["time_ps"] == "ps"
    assert table.attrs["labels"]["value"] == "Ligand RMSD"


def test_read_table_round_trips_the_plain_csv_dialect(outputs: Path) -> None:
    table = read_table(outputs / "watpocket_sys.csv")
    assert table is not None
    assert set(table.columns) == {"frame", "time_ps", "water_count", "water_resids"}
    assert table.attrs["artifact"] == "WatpocketCSVFile"
    assert table.attrs["dialect"] == "csv"
    assert table.attrs["units"]["water_count"] == "count"


def test_read_table_round_trips_the_prolif_multiindex_dialect(outputs: Path) -> None:
    table = read_table(outputs / "prolif-contacts_sys.csv")
    assert table is not None
    assert isinstance(table.columns, pd.MultiIndex)
    assert table.columns.nlevels == 4
    assert table.columns[0] == ("LIG1", "TYR42.A", "Hydrophobic", "C1-CZ")
    assert len(table) == len(FRAMES)
    assert table.attrs["dialect"] == DIALECT_PROLIF_WIDE
    # No flat column name survives that parse, so there is nothing to unit-annotate.
    assert table.attrs["units"] == {}


def test_read_table_returns_none_for_a_missing_file(tmp_path: Path) -> None:
    assert read_table(tmp_path / "ligand-rmsd_absent.dat") is None


def test_read_table_returns_none_for_an_empty_file(tmp_path: Path) -> None:
    empty = tmp_path / "watpocket_sys.csv"
    empty.write_text("", encoding="utf-8")
    assert read_table(empty) is None


def test_read_table_returns_none_for_a_header_only_file(tmp_path: Path) -> None:
    header_only = tmp_path / "watpocket_sys.csv"
    header_only.write_text("frame,time_ps,water_count,water_resids\n", encoding="utf-8")
    assert read_table(header_only) is None


def test_read_table_returns_none_for_an_opaque_artifact(outputs: Path, caplog) -> None:
    with caplog.at_level(logging.INFO, logger="amberscope.analysis.load"):
        assert read_table(outputs / "contact-barcode_sys.png") is None
    assert "opaque" in caplog.text


def test_read_table_accepts_an_explicit_artifact_class(outputs: Path) -> None:
    """The caller may state what the file is instead of relying on its name."""
    renamed = outputs / "not-a-registered-name.dat"
    renamed.write_text((outputs / "ligand-rmsd_sys.dat").read_text(encoding="utf-8"), encoding="utf-8")
    assert read_table(renamed) is None
    table = read_table(renamed, LigandRMSDDataFile)
    assert table is not None
    assert list(table.columns) == ["frame", "time_ps", "value"]


# ------------------------------------------------------------------- discover


def test_discover_resolves_a_directory_of_mixed_outputs(outputs: Path) -> None:
    refs = discover(outputs)
    resolved = {ref.path.name: ref.artifact_type for ref in refs}
    assert resolved == {
        "ligand-rmsd_sys.dat": LigandRMSDDataFile,
        "watpocket_sys.csv": WatpocketCSVFile,
        "protein-ligand-hbonds_sys.csv": ProteinLigandHBondCSVFile,
        "prolif-contacts_sys.csv": ProLIFContactsCSVFile,
        "contact-frequency-summary_sys.csv": ContactFrequencySummaryCSVFile,
        "contact-barcode_sys.png": ContactBarcodePlotPNG,
    }
    assert all(isinstance(ref, OutputRef) for ref in refs)
    assert all(ref.schema is not None for ref in refs)
    assert [ref.path for ref in refs] == sorted(ref.path for ref in refs), "discovery order must be stable"


def test_discover_skips_files_that_resolve_to_nothing(outputs: Path, caplog) -> None:
    (outputs / "mdin").write_text("&cntrl\n/\n", encoding="utf-8")
    (outputs / "notes.txt").write_text("nothing to see", encoding="utf-8")
    with caplog.at_level(logging.DEBUG, logger="amberscope.analysis.load"):
        refs = discover(outputs)
    names = {ref.path.name for ref in refs}
    assert "mdin" not in names
    assert "notes.txt" not in names
    assert len(refs) == 6


def test_discover_is_unchanged_by_the_presence_of_a_manifest(outputs: Path) -> None:
    """The manifest is an optimization; it must not change the answer."""
    without = discover(outputs)

    # Synthesized by hand rather than imported: the writer is another agent's
    # module and may not exist yet, and the loader must tolerate any shape.
    manifest = {
        "version": 1,
        "outputs": [
            {"path": ref.path.name, "artifact": ref.artifact_type.__name__, "row_scope": ref.schema.row_scope}
            for ref in without
        ],
    }
    (outputs / "scope-manifest_sys.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")

    with_manifest = discover(outputs)
    assert with_manifest == without
    assert not any(ref.path.name.startswith("scope-manifest_") for ref in with_manifest)


def test_discover_falls_back_when_the_manifest_is_unparseable(outputs: Path) -> None:
    without = discover(outputs)
    (outputs / "scope-manifest_broken.json").write_text("{not json at all", encoding="utf-8")
    assert discover(outputs) == without


def test_discover_ignores_manifest_entries_naming_unknown_classes(outputs: Path) -> None:
    without = discover(outputs)
    manifest = {"outputs": [{"path": "ligand-rmsd_sys.dat", "artifact": "NoSuchArtifactClass"}]}
    (outputs / "scope-manifest_sys.json").write_text(json.dumps(manifest), encoding="utf-8")
    assert discover(outputs) == without


def test_discover_returns_empty_for_a_non_directory(tmp_path: Path) -> None:
    assert discover(tmp_path / "does-not-exist") == []


# ----------------------------------------------------- deliberately no series


def test_read_series_returns_none_for_a_reduction(outputs: Path, caplog) -> None:
    with caplog.at_level(logging.INFO, logger="amberscope.analysis.load"):
        assert read_series(outputs / "contact-frequency-summary_sys.csv") is None
    assert "reduction" in caplog.text


def test_read_series_returns_none_for_an_opaque_artifact(outputs: Path, caplog) -> None:
    with caplog.at_level(logging.INFO, logger="amberscope.analysis.load"):
        assert read_series(outputs / "contact-barcode_sys.png") is None
    assert "opaque" in caplog.text


def test_read_series_returns_none_for_the_prolif_wide_matrix(outputs: Path) -> None:
    assert read_series(outputs / "prolif-contacts_sys.csv") is None


def test_read_series_returns_none_for_a_missing_file(tmp_path: Path) -> None:
    assert read_series(tmp_path / "ligand-rmsd_sys.dat") is None


def test_read_series_returns_none_for_an_unknown_metric(outputs: Path) -> None:
    assert read_series(outputs / "watpocket_sys.csv", metric="not_a_metric") is None


def test_read_series_accepts_an_output_ref(outputs: Path) -> None:
    ref = next(r for r in discover(outputs) if r.artifact_type is LigandRMSDDataFile)
    series = read_series(ref)
    assert series is not None
    assert series["metric"].unique().tolist() == ["ligand-rmsd"]


# ------------------------------------------------------------------- metadata


def test_read_series_publishes_the_column_unit_vocabulary(outputs: Path) -> None:
    """The closed ``UNIT_VOCABULARY`` value wins over ``Metric.unit``'s display text."""
    series = read_series(outputs / "ligand-rmsd_sys.dat")
    assert series is not None
    assert series.attrs["unit"] == "angstrom"
    assert series.attrs["label"] == "Ligand RMSD"
    assert series.attrs["artifact"] == "LigandRMSDDataFile"


def test_read_series_falls_back_to_the_metric_unit_for_a_count(outputs: Path) -> None:
    """A ``count`` metric has no source column, so there is no ``Column`` to prefer."""
    axis = frame_index(read_table(outputs / "ligand-rmsd_sys.dat"))
    series = read_series(outputs / "protein-ligand-hbonds_sys.csv", index=axis)
    assert series is not None
    assert series.attrs["unit"] == "count"
    assert series.attrs["label"] == "Hydrogen bonds"
    assert series.attrs["row_scope"] == ROW_SCOPE_EVENT


# ----------------------------------------------------------- inferred axis


def test_read_series_warns_when_it_has_to_infer_the_event_axis(outputs: Path, caplog) -> None:
    """Without an index the trailing empty frames cannot be recovered -- so warn."""
    with caplog.at_level(logging.WARNING, logger="amberscope.analysis.load"):
        series = read_series(outputs / "protein-ligand-hbonds_sys.csv")
    assert series is not None
    assert "biased upward" in caplog.text
    # Only the frames that actually produced an event are present.
    assert series["frame"].tolist() == list(HBOND_FRAMES)


# -------------------------------------------------------------- read_directory


def test_read_directory_keys_every_metric_bearing_output(outputs: Path) -> None:
    series = read_directory(outputs)
    assert set(series) == {"ligand-rmsd", "watpocket:water_count", "protein-ligand-hbonds:count"}
    for frame in series.values():
        assert list(frame.columns) == ["frame", "time_ps", "metric", "value"]
        assert frame["frame"].tolist() == list(FRAMES)


def test_read_directory_densifies_against_the_shared_frame_axis(outputs: Path) -> None:
    """The RMSD series supplies the axis the sparse H-bond table is filled onto."""
    series = read_directory(outputs)
    hbonds = series["protein-ligand-hbonds:count"]
    counts = dict(zip(hbonds["frame"].tolist(), hbonds["value"].tolist()))
    assert [counts[frame] for frame in EMPTY_FRAMES] == [0.0, 0.0]


def test_read_directory_warns_when_no_frame_dense_source_exists(tmp_path: Path, caplog) -> None:
    write_hbond_csv(tmp_path)
    with caplog.at_level(logging.WARNING, logger="amberscope.analysis.load"):
        series = read_directory(tmp_path)
    assert set(series) == {"protein-ligand-hbonds:count"}
    assert "no frame-dense output" in caplog.text


def test_read_directory_is_empty_for_a_directory_with_nothing_collectable(tmp_path: Path) -> None:
    write_contact_frequency_csv(tmp_path)
    write_barcode_png(tmp_path)
    assert read_directory(tmp_path) == {}


# ------------------------------------------------------------- analysis labels


def test_a_sysname_discriminator_is_not_mistaken_for_a_label(outputs: Path) -> None:
    """``ligand-rmsd_sys.dat`` must keep publishing the bare ``ligand-rmsd``.

    The filename grammar spends ``_`` on the sysname and discriminator slots, so a
    label delimited with ``_`` would be indistinguishable from either and would
    silently rename every existing metric. This is the regression test for that
    choice: if the separator ever changes to ``_``, this fails first.
    """
    ref = ref_for(outputs / "ligand-rmsd_sys.dat")
    assert ref is not None
    assert ref.label == ""
    assert ref.prefix == "ligand-rmsd"
    assert analysis_label_for(Path("ligand-rmsd_sys_first.dat"), "ligand-rmsd") == ""


def test_labeled_output_publishes_a_labeled_metric(tmp_path: Path) -> None:
    path = write_rmsd_dat(tmp_path, name="ligand-rmsd@lig1.dat")

    ref = ref_for(path)
    assert ref is not None
    assert ref.base_prefix == "ligand-rmsd"
    assert ref.label == "lig1"
    assert ref.prefix == "ligand-rmsd@lig1"

    series = read_series(path)
    assert series is not None
    assert series["metric"].unique().tolist() == ["ligand-rmsd@lig1"]


def test_a_label_survives_alongside_a_sysname_slot(tmp_path: Path) -> None:
    """Grammar order is ``{prefix}[@{label}][_{sysname}]`` -- both slots coexist."""
    path = write_rmsd_dat(tmp_path, name="ligand-rmsd@lig1_sys.dat")

    ref = ref_for(path)
    assert ref is not None
    assert ref.label == "lig1"
    assert ref.prefix == "ligand-rmsd@lig1"


def test_read_directory_keeps_both_labeled_outputs(tmp_path: Path, caplog) -> None:
    """Two ligands' series must both survive, not race for one metric key.

    Unlabeled, the second file lost: ``read_directory`` keys by metric name, finds
    ``ligand-rmsd`` taken, warns and drops it. That is silent data loss for exactly
    the dual-topology case the label exists to serve.
    """
    write_rmsd_dat(tmp_path, name="ligand-rmsd@lig1.dat")
    write_rmsd_dat(tmp_path, name="ligand-rmsd@lig2.dat")

    with caplog.at_level(logging.WARNING):
        series = read_directory(tmp_path)

    assert set(series) == {"ligand-rmsd@lig1", "ligand-rmsd@lig2"}
    assert "keeping the first" not in caplog.text


def test_read_directory_still_warns_for_a_genuine_duplicate(tmp_path: Path, caplog) -> None:
    """The warning is not disabled -- it now fires only when it should."""
    write_rmsd_dat(tmp_path, name="ligand-rmsd@lig1.dat")
    write_rmsd_dat(tmp_path, name="ligand-rmsd@lig1_second.dat")

    with caplog.at_level(logging.WARNING):
        series = read_directory(tmp_path)

    assert set(series) == {"ligand-rmsd@lig1"}
    assert "keeping the first" in caplog.text


def test_read_series_selects_a_metric_by_either_name(tmp_path: Path) -> None:
    """``_select_metric`` must accept the declared name and the labeled one alike.

    ``read_directory`` passes the bare declared name; a caller reading the collected
    CSV has only the labeled one. Both call styles reach the same series.
    """
    path = write_hbond_csv(tmp_path, name="protein-ligand-hbonds@lig1.csv")

    by_declared = read_series(path, metric="count")
    by_labeled = read_series(path, metric="protein-ligand-hbonds@lig1:count")
    assert by_declared is not None
    assert by_labeled is not None
    assert by_declared["metric"].unique().tolist() == ["protein-ligand-hbonds@lig1:count"]
    assert by_labeled["value"].tolist() == by_declared["value"].tolist()


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("ligand-rmsd@lig1", ("ligand-rmsd", "lig1")),
        ("protein-ligand-hbonds@lig1:count", ("protein-ligand-hbonds:count", "lig1")),
        ("ligand-rmsd", ("ligand-rmsd", "")),
        ("watpocket:water_count", ("watpocket:water_count", "")),
    ],
)
def test_split_labeled_metric_round_trips(name: str, expected: tuple[str, str]) -> None:
    assert split_labeled_metric(name) == expected
