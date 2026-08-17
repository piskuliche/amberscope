"""Local-disk teardown: sizing that ignores links, removal that never follows them."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from amberscope.rerun import reap


def _staged_tree(root: Path) -> Path:
    """Build a miniature of the layout ``stage_run_group`` produces.

    ``__trials__`` holds the real bytes; ``__seed__`` and the node ``work_dir`` hold
    **relative** symlinks into it, exactly as ``stage._link_relative``,
    ``ScopeRerunSource._materialize`` and ``ScopeStateSlice._materialize_trajectory``
    write them.
    """
    trial = root / "__trials__" / "t0_complex"
    trial.mkdir(parents=True)
    (trial / "complex_jmc28_0.00000.nc").write_bytes(b"x" * 1000)
    (trial / "complex_jmc28.parm7").write_bytes(b"y" * 24)

    for holder in ("jmc28/__seed__", "scope_slice_t0_complex_first"):
        directory = root / holder
        directory.mkdir(parents=True)
        for source in sorted(trial.iterdir()):
            link = directory / source.name
            link.symlink_to(os.path.relpath(source, start=link.parent))
    return root


# ---------------------------------------------------------------------------
# tree_bytes
# ---------------------------------------------------------------------------


def test_tree_bytes_counts_a_trajectory_once_however_many_links_point_at_it(tmp_path: Path) -> None:
    """The figure has to equal the disk space a reap frees.

    Every trajectory in a staged tree is reachable three ways -- through
    ``__trials__``, through ``__seed__``, and through each slice's ``work_dir``. Any
    of those that followed its link would report ~3x the real usage, and the log
    line would then be telling an operator watching ``du`` a number that never matches.
    """
    root = _staged_tree(tmp_path / "unit")
    real_bytes = 1000 + 24

    counted = reap.tree_bytes(root)
    assert real_bytes <= counted < 2 * real_bytes
    assert reap.tree_bytes(root / "__trials__") == real_bytes


def test_tree_bytes_of_a_missing_path_is_zero(tmp_path: Path) -> None:
    """So a caller can report a no-op reap without a separate existence check."""
    assert reap.tree_bytes(tmp_path / "never-staged") == 0


def test_tree_bytes_survives_a_dangling_link(tmp_path: Path) -> None:
    """Expected, not exceptional: reaping ``__trials__`` first leaves exactly this."""
    root = _staged_tree(tmp_path / "unit")
    reap.reap_tree(root / "__trials__")
    assert reap.tree_bytes(root) >= 0


def test_tree_bytes_of_a_single_file_is_its_size(tmp_path: Path) -> None:
    path = tmp_path / "one.nc"
    path.write_bytes(b"z" * 77)
    assert reap.tree_bytes(path) == 77


# ---------------------------------------------------------------------------
# reap_tree
# ---------------------------------------------------------------------------


def test_reap_tree_deletes_the_links_and_never_their_targets(tmp_path: Path) -> None:
    """The property the whole design rests on.

    Reaping the analysis output must not be able to reach through a slice's symlink
    into the trajectory it aliases -- and reaping ``__trials__`` must leave the rest
    of the tree standing rather than half-deleted.
    """
    root = _staged_tree(tmp_path / "unit")
    slice_dir = root / "scope_slice_t0_complex_first"
    trajectory = root / "__trials__" / "t0_complex" / "complex_jmc28_0.00000.nc"

    reap.reap_tree(slice_dir)

    assert not slice_dir.exists()
    assert trajectory.is_file()
    assert trajectory.stat().st_size == 1000


def test_reap_tree_returns_the_bytes_it_freed(tmp_path: Path) -> None:
    root = _staged_tree(tmp_path / "unit")
    freed = reap.reap_tree(root / "__trials__")
    assert freed == 1000 + 24
    assert not (root / "__trials__").exists()


def test_reap_tree_of_a_missing_path_is_a_no_op(tmp_path: Path) -> None:
    """Safe to call on a unit that was never staged -- which is the failure path."""
    assert reap.reap_tree(tmp_path / "never-staged") == 0


def test_reap_tree_leaves_no_trace_of_the_unit(tmp_path: Path) -> None:
    root = _staged_tree(tmp_path / "unit")
    assert reap.reap_tree(root) > 0
    assert not root.exists()
    assert tmp_path.is_dir()


# ---------------------------------------------------------------------------
# prune_empty_parents
# ---------------------------------------------------------------------------


def test_prune_empty_parents_walks_up_and_stops_at_stop(tmp_path: Path) -> None:
    """A partitioned CBFE group leaves ``<out>/<group>/`` behind once its last
    partition is reaped, and that intermediate directory has to go too."""
    partition = tmp_path / "out" / "jmc28-a1b2c3d4-2026-06-30" / "binder_dst"
    partition.mkdir(parents=True)
    stop = tmp_path / "out"

    assert reap.prune_empty_parents(partition, stop=stop) == 2
    assert not partition.exists()
    assert not partition.parent.exists()
    assert stop.is_dir(), "the root the caller named is never removed"


def test_prune_empty_parents_never_removes_stop_even_when_empty(tmp_path: Path) -> None:
    """``--out`` belongs to whoever passed it."""
    stop = tmp_path / "out"
    stop.mkdir()
    assert reap.prune_empty_parents(stop, stop=stop) == 0
    assert stop.is_dir()


def test_prune_empty_parents_halts_at_a_sibling_that_is_still_staged(tmp_path: Path) -> None:
    """The first two partitions of a split group must not prune the group directory
    out from under the third."""
    group = tmp_path / "out" / "jmc28-a1b2c3d4-2026-06-30"
    reaped = group / "complex"
    surviving = group / "binder_src"
    reaped.mkdir(parents=True)
    surviving.mkdir(parents=True)

    assert reap.prune_empty_parents(reaped, stop=tmp_path / "out") == 1
    assert not reaped.exists()
    assert group.is_dir()
    assert surviving.is_dir()


def test_prune_empty_parents_ignores_a_path_outside_stop(tmp_path: Path) -> None:
    """Nothing above ``stop`` is ever reachable, whatever it is handed."""
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    stop = tmp_path / "out"
    stop.mkdir()

    assert reap.prune_empty_parents(outside, stop=stop) == 0
    assert outside.is_dir()


@pytest.mark.parametrize("missing", ["absent", "absent/deeper"])
def test_prune_empty_parents_tolerates_a_missing_start(tmp_path: Path, missing: str) -> None:
    stop = tmp_path / "out"
    stop.mkdir()
    assert reap.prune_empty_parents(stop / missing, stop=stop) == 0
    assert stop.is_dir()
