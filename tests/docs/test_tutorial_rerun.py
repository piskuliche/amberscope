"""Guard for ``docs/user/tutorials/after-the-fact.md``.

That page has two halves, and both are pinned here:

**(a) Re-running the pipeline over an archived backup.**  The ``scopererun`` command
line the page prints is guarded by *parsing* it -- never by executing it, which
would need S3 -- and the local, no-S3 ``ScopeRerunFlow`` snippet is built and
inspected.

**(b) No pipeline at all.**  The ``amberscope.analysis`` reading snippets are run
over a synthetic output directory, in the fixture style of
``tests/analysis/test_load.py``.

The page footer names this module.  Nothing is launched, and nothing touches the
network.
"""

from __future__ import annotations

from pathlib import Path

import pandas as pd
import pytest

from amberscope.analysis.load import discover, read_directory, read_series, read_table
from amberscope.artifacts.analysis import WatpocketCSVFile
from amberscope.cli import rerun as cli
from amberscope.flows.rerun import ScopeRerunFlow
from amberscope.injection import AnalysisSpec
from amberscope.injection.inject import dual_topology_ligands
from amberscope.worknodes import ScopeRerunSource, ScopeStateSlice

FRAMES: tuple[int, ...] = (0, 1, 2, 3, 4, 5)
TIMES: tuple[float, ...] = tuple(10.0 * frame for frame in FRAMES)


# --------------------------------------------------------------- (a) the CLI


def test_the_archived_command_line_the_page_prints_parses() -> None:
    """The page's first snippet, argument for argument.

    Parsed, never run: executing it would list an S3 bucket.  What this pins is that
    every flag the page names still exists and still means what the page says.
    """
    argv = [
        "s3://my-bucket/backups/campaign",
        "--out",
        "./stage",
        "--analysis",
        "default",
        "--analysis",
        "rem",
        "--states",
        "first,last",
        "--s3-analysis-url",
        "s3://my-bucket/analysis",
        "--dry-run",
    ]
    args = cli.build_parser().parse_args(argv)

    assert args.s3_backup_url == "s3://my-bucket/backups/campaign"
    assert args.output_root == Path("stage")
    assert args.analysis == ["default", "rem"]
    # `--states` is parsed by the parser itself, so the symbolic windows stay symbolic.
    assert args.states == ("first", "last")
    assert args.s3_analysis_url == "s3://my-bucket/analysis"
    assert args.dry_run is True

    spec = cli.resolve_spec(args.analysis)
    assert len(spec) == len(AnalysisSpec.default() | AnalysisSpec.rem())


def test_the_dual_topology_flag_the_page_prints_resolves_to_the_shared_pair() -> None:
    """The page's dual-topology variant.  ``--dual-topology`` must resolve to exactly
    what a live ``inject_dual_topology_analysis`` uses, or a rerun's node ids -- and
    therefore its S3 keys -- stop matching the live run's."""
    args = cli.build_parser().parse_args(
        ["s3://my-bucket/backups/edge", "--out", "./stage", "--dual-topology", "--dry-run"]
    )
    assert args.dual_topology is True

    resolved = cli.resolve_ligands(args.ligands, args.dual_topology)
    assert tuple(resolved) == dual_topology_ligands()
    assert [t.selection for t in resolved] == ["resname L01", "resname L02"]


def test_the_auto_legs_flag_the_page_mentions_defaults_on() -> None:
    """The page says a whole-campaign sweep partitions a CBFE edge automatically."""
    parser = cli.build_parser()
    assert parser.parse_args(["s3://b/p", "--out", "./s"]).auto_legs is True
    assert parser.parse_args(["s3://b/p", "--out", "./s", "--no-auto-legs"]).auto_legs is False


# ------------------------------------------------- (a) the local, no-S3 flow


def _source(tmp_path: Path, trial: int, leg: str, env: str) -> ScopeRerunSource:
    """One staged ``(trial, leg)`` unit.

    ``trial_dir`` is not read at construction time -- ``read_payload`` opens it only
    when the node actually runs -- so a path under ``tmp_path`` is enough to build
    and inspect the graph.
    """
    return ScopeRerunSource(
        f"t{trial}_{leg}_abfeproduction",
        trial_dir=tmp_path / "__trials__" / f"t{trial}_{leg}",
        trial=trial,
        leg=leg,
        env=env,
    )


def test_the_local_rerun_flow_snippet_builds_the_quoted_graph(tmp_path: Path) -> None:
    """The page's ``ScopeRerunFlow`` snippet: sources in, analysis subgraph out."""
    sources = [
        _source(tmp_path, 0, "complex", "complex"),
        _source(tmp_path, 1, "complex", "complex"),
    ]

    flow = ScopeRerunFlow(
        sources=sources,
        spec=AnalysisSpec.ligand_rmsd(),
        states=("first", "last"),
    )

    for source in sources:
        assert flow.dag.has_edge(flow.root, source)

    slices = [n for n in flow.dag.nodes if isinstance(n, ScopeStateSlice)]
    assert len(slices) == 4  # 2 sources x 2 windows
    assert len(flow.analysis_nodes) == 4  # one ligand RMSD per (source, window)
    assert flow.collector is not None and flow.reporter is not None


def test_an_empty_source_list_is_refused_up_front(tmp_path: Path) -> None:
    """The page's warning: this flow analyses what you staged, so nothing staged is
    an error rather than an empty run."""
    with pytest.raises(ValueError, match="at least one ScopeRerunSource"):
        ScopeRerunFlow(sources=[], spec=AnalysisSpec.ligand_rmsd())


def test_two_ligands_on_a_single_ligand_cbfe_leg_are_refused(tmp_path: Path) -> None:
    """The page's limits box.  A flow *is* one graph, so it refuses rather than
    partitioning -- partitioning is the runner's job, one flow per partition."""
    ligand1, ligand2 = dual_topology_ligands()
    with pytest.raises(ValueError):
        ScopeRerunFlow(
            sources=[_source(tmp_path, 0, "binder_src", "binder")],
            spec=AnalysisSpec.ligand_rmsd(),
            ligands=(ligand1, ligand2),
        )


# ------------------------------------------------------- (b) just reading files


@pytest.fixture
def outputs(tmp_path: Path) -> Path:
    """A synthetic analysis output directory: one frame-dense ``.dat`` and one CSV."""
    dat = tmp_path / "ligand-rmsd_sys.dat"
    dat.write_text(
        "# frame time_ps rmsd\n" + "\n".join(f"{f} {t:.1f} {1.0 + 0.1 * f:.4f}" for f, t in zip(FRAMES, TIMES)) + "\n",
        encoding="utf-8",
    )
    pd.DataFrame(
        {
            "frame": FRAMES,
            "time_ps": TIMES,
            "water_count": [4, 5, 3, 6, 2, 4],
            "water_resids": ["1 2 3 4", "1 2 3 4 5", "1 2 3", "1 2 3 4 5 6", "1 2", "1 2 3 4"],
        }
    ).to_csv(tmp_path / "watpocket_sys.csv", index=False)
    return tmp_path


def test_the_discover_snippet_names_every_output_it_finds(outputs: Path) -> None:
    """The page's ``discover`` snippet: what is in this directory, and what is it."""
    refs = discover(outputs)
    by_prefix = {ref.prefix: ref for ref in refs}

    assert "ligand-rmsd" in by_prefix
    assert "watpocket" in by_prefix
    assert by_prefix["watpocket"].artifact_type is WatpocketCSVFile


def test_the_read_series_snippet_returns_the_one_fixed_shape(outputs: Path) -> None:
    """The page's central claim about ``read_series``: four columns, fixed names and
    dtypes, whatever the producer or the dialect."""
    series = read_series(outputs / "ligand-rmsd_sys.dat")

    assert series is not None
    assert list(series.columns) == ["frame", "time_ps", "metric", "value"]
    assert len(series) == len(FRAMES)
    assert series["frame"].tolist() == list(FRAMES)
    assert pd.api.types.is_numeric_dtype(series["value"])

    # The same call over a CSV producer returns the identical shape.
    watpocket = read_series(outputs / "watpocket_sys.csv", metric="water_count")
    assert watpocket is not None
    assert list(watpocket.columns) == list(series.columns)


def test_the_read_table_snippet_returns_the_raw_frame(outputs: Path) -> None:
    """The page's "I want the raw columns" snippet."""
    table = read_table(outputs / "watpocket_sys.csv", WatpocketCSVFile)
    assert table is not None
    assert "water_count" in table.columns
    assert len(table) == len(FRAMES)


def test_the_read_directory_snippet_reads_everything_at_once(outputs: Path) -> None:
    """The page's bulk-read snippet."""
    tables = read_directory(outputs)
    assert tables
    assert any("watpocket" in str(key) for key in tables)
