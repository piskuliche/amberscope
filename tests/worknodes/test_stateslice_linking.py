"""Unit tests for ``ScopeStateSlice.link_trajectory``.

These tests need no alchemical benchmark data: ``ScopeStateSlice`` never parses the
trajectory, it only materializes it, so synthetic ``.nc`` payloads are enough and nothing is
read from (or written to) ``tests/data/integration/**``.
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path
from typing import Optional

import pytest

from amberstudio.artifacts import (
    ArtifactContainer,
    ComplexProteinLigandReferenceRestart,
    ComplexProteinLigandTopology,
    ComplexProteinLigandTrajectoryNCStates,
)
from amberstudio.flows import FlowABFEProduction

from amberscope.injection import AnalysisSpec, inject_analysis
from amberscope.worknodes.stateslice import LINK_ALWAYS, LINK_AUTO, LINK_NEVER, ScopeStateSlice

SYSNAME = "sys"
LAMBDAS = ("0.00000", "0.10000", "0.20000")
#: Big enough that a symlink's own size is unmistakably smaller.
PAYLOAD_SIZE = 64 * 1024


def _payload(lambda_value: str) -> bytes:
    """Return deterministic, per-window-distinct bytes."""
    seed = lambda_value.encode("utf-8")
    return (seed * (PAYLOAD_SIZE // len(seed) + 1))[:PAYLOAD_SIZE]


@pytest.fixture
def slice_tree(tmp_path: Path) -> Path:
    """Build ``<root>/source`` holding three lambda windows, a topology and a reference."""
    root = tmp_path / "tree"
    source = root / "source"
    source.mkdir(parents=True)
    for lambda_value in LAMBDAS:
        (source / f"complex_{SYSNAME}_{lambda_value}.nc").write_bytes(_payload(lambda_value))
    (source / f"complex_{SYSNAME}.parm7").write_text("topology\n", encoding="utf-8")
    (source / f"complexref_{SYSNAME}.rst7").write_text("reference\n", encoding="utf-8")
    (root / "run").mkdir()
    return root


def _container(root: Path, *, with_reference: bool = True) -> ArtifactContainer:
    source = root / "source"
    artifacts = [
        ComplexProteinLigandTopology(source / f"complex_{SYSNAME}.parm7"),
        ComplexProteinLigandTrajectoryNCStates(source / f"complex_{SYSNAME}_{LAMBDAS[0]}.nc"),
    ]
    if with_reference:
        artifacts.append(ComplexProteinLigandReferenceRestart(source / f"complexref_{SYSNAME}.rst7"))
    return ArtifactContainer(SYSNAME, artifacts)


def _run_slice(
    root: Path,
    *,
    wnid: str,
    state: str = "last",
    link_trajectory: str = LINK_AUTO,
    remote_server: Optional[str] = None,
) -> ArtifactContainer:
    """Run one ``ScopeStateSlice`` inside ``<root>/run`` and return its output container."""
    kwargs: dict[str, object] = {}
    if remote_server is not None:
        # `Command` refuses a half-configured remote setup, so both must be set together.
        kwargs["remote_server"] = remote_server
        kwargs["remote_base_dir"] = "/remote/base"
    node = ScopeStateSlice(
        wnid=wnid,
        state=state,
        link_trajectory=link_trajectory,  # type: ignore[arg-type]
        **kwargs,  # type: ignore[arg-type]
    )
    return node.run(_container(root), cwd=root / "run", sysname=SYSNAME)


def _trajectory_path(result: ArtifactContainer) -> Path:
    return Path(result["BaseTrajectoryFile"].filepath)


# --------------------------------------------------------------------------------------
# 1-3: local runs produce a relative link resolving to the requested window
# --------------------------------------------------------------------------------------


def test_local_run_symlinks_the_trajectory(slice_tree: Path) -> None:
    """Item 1: with the default ``"auto"`` mode and no remote server, the ``.nc`` is a link."""
    path = _trajectory_path(_run_slice(slice_tree, wnid="scope_slice_auto_local"))
    assert path.is_symlink()
    assert path.exists(), "the link must not dangle"


def test_symlink_target_is_relative(slice_tree: Path) -> None:
    """Item 2: the stored target is relative, never the absolute path ``symlink_to`` writes."""
    path = _trajectory_path(_run_slice(slice_tree, wnid="scope_slice_relative"))
    target = os.readlink(path)
    assert not Path(target).is_absolute(), f"expected a relative link target, got {target!r}"
    assert target.startswith(".."), target


@pytest.mark.parametrize("state, expected_lambda", [("first", LAMBDAS[0]), ("last", LAMBDAS[-1])])
def test_symlink_resolves_to_the_requested_window(slice_tree: Path, state: str, expected_lambda: str) -> None:
    """Item 3: the link resolves to the right window, not a neighbouring one."""
    path = _trajectory_path(_run_slice(slice_tree, wnid=f"scope_slice_window_{state}", state=state))
    source = slice_tree / "source" / f"complex_{SYSNAME}_{expected_lambda}.nc"

    assert path.name == source.name
    assert path.resolve() == source.resolve()
    assert path.read_bytes() == _payload(expected_lambda)
    for other in LAMBDAS:
        if other != expected_lambda:
            assert path.read_bytes() != _payload(other)


# --------------------------------------------------------------------------------------
# 4-5: the three modes
# --------------------------------------------------------------------------------------


def test_auto_falls_back_to_a_copy_when_remote(slice_tree: Path) -> None:
    """Item 4: ``"auto"`` copies whenever ``remote_server`` is set."""
    path = _trajectory_path(_run_slice(slice_tree, wnid="scope_slice_auto_remote", remote_server="fakehost"))
    assert not path.is_symlink()
    assert path.is_file()
    assert path.read_bytes() == _payload(LAMBDAS[-1])


def test_never_always_copies(slice_tree: Path) -> None:
    """Item 5a: ``"never"`` reproduces the pre-existing copy behaviour."""
    path = _trajectory_path(_run_slice(slice_tree, wnid="scope_slice_never", link_trajectory=LINK_NEVER))
    assert not path.is_symlink()
    assert path.is_file()
    assert path.read_bytes() == _payload(LAMBDAS[-1])


def test_always_links_even_with_a_remote_server(slice_tree: Path) -> None:
    """Item 5b: ``"always"`` links regardless of ``remote_server``."""
    path = _trajectory_path(
        _run_slice(
            slice_tree,
            wnid="scope_slice_always_remote",
            link_trajectory=LINK_ALWAYS,
            remote_server="fakehost",
        )
    )
    assert path.is_symlink()
    assert not Path(os.readlink(path)).is_absolute()


def test_unknown_mode_is_rejected() -> None:
    """An unsupported mode fails loudly at construction, not silently at run time."""
    with pytest.raises(ValueError, match="link_trajectory"):
        ScopeStateSlice(wnid="scope_slice_bad_mode", link_trajectory="hardlink")  # type: ignore[arg-type]


def test_mode_is_case_insensitive_and_defaults_to_auto() -> None:
    assert ScopeStateSlice(wnid="scope_slice_default").link_trajectory == LINK_AUTO
    assert ScopeStateSlice(wnid="scope_slice_upper", link_trajectory="ALWAYS").link_trajectory == LINK_ALWAYS  # type: ignore[arg-type]


# --------------------------------------------------------------------------------------
# 6: topology and reference are real files in every mode
# --------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "mode, remote_server",
    [
        (LINK_AUTO, None),
        (LINK_AUTO, "fakehost"),
        (LINK_ALWAYS, None),
        (LINK_ALWAYS, "fakehost"),
        (LINK_NEVER, None),
    ],
)
def test_topology_and_reference_are_always_real_files(
    slice_tree: Path, mode: str, remote_server: Optional[str]
) -> None:
    """Item 6: only the trajectory is ever a link."""
    wnid = f"scope_slice_forward_{mode}_{remote_server or 'local'}"
    result = _run_slice(slice_tree, wnid=wnid, link_trajectory=mode, remote_server=remote_server)

    for key in ("BaseTopologyFile", "BaseStructureReferenceFile"):
        path = Path(result[key].filepath)
        assert not path.is_symlink(), f"{key} must stay a real copy in mode {mode!r}"
        assert path.is_file()
        assert path.parent == (slice_tree / "run" / wnid)


# --------------------------------------------------------------------------------------
# 7: relative links survive a move of the whole tree
# --------------------------------------------------------------------------------------


def test_link_survives_a_move_of_the_whole_tree(slice_tree: Path, tmp_path: Path) -> None:
    """Item 7: this is what relative targets buy; plain ``symlink_to`` would fail here."""
    wnid = "scope_slice_moved"
    before = _trajectory_path(_run_slice(slice_tree, wnid=wnid))
    assert before.is_symlink() and before.exists()

    moved_root = tmp_path / "relocated"
    shutil.move(str(slice_tree), str(moved_root))
    assert not slice_tree.exists(), "the original tree must be gone, so no stale target can rescue the link"

    after = moved_root / "run" / wnid / before.name
    assert after.is_symlink()
    assert after.exists(), "the relative link must still resolve after the move"
    assert after.resolve() == (moved_root / "source" / before.name).resolve()
    assert after.read_bytes() == _payload(LAMBDAS[-1])


# --------------------------------------------------------------------------------------
# 8: the disk saving is real
# --------------------------------------------------------------------------------------


def test_symlink_consumes_no_trajectory_sized_disk(slice_tree: Path) -> None:
    """Item 8: ``lstat`` (the link itself) is tiny; ``stat`` (the target) is the full file."""
    path = _trajectory_path(_run_slice(slice_tree, wnid="scope_slice_disk"))
    source = slice_tree / "source" / path.name

    assert path.lstat().st_size < 512
    assert path.stat().st_size == PAYLOAD_SIZE == source.stat().st_size


def test_copy_consumes_full_size(slice_tree: Path) -> None:
    """The contrast case: a copy really does duplicate the bytes."""
    path = _trajectory_path(_run_slice(slice_tree, wnid="scope_slice_disk_copy", link_trajectory=LINK_NEVER))
    assert path.lstat().st_size == PAYLOAD_SIZE


# --------------------------------------------------------------------------------------
# injection forwards the parameter
# --------------------------------------------------------------------------------------


def test_inject_analysis_forwards_link_trajectory() -> None:
    """``inject_analysis`` must let the caller pick the mode for every slice it creates."""
    flow = FlowABFEProduction(heating_restraint_mask=":1-10", name="abfe_link", end_trial_complex=1, end_trial_binder=1)
    result = inject_analysis(flow, AnalysisSpec.rmsd(), states=("last",), link_trajectory=LINK_NEVER)

    assert result.slices, "expected at least one ScopeStateSlice"
    assert all(node.link_trajectory == LINK_NEVER for node in result.slices)


def test_inject_analysis_defaults_to_auto() -> None:
    flow = FlowABFEProduction(
        heating_restraint_mask=":1-10", name="abfe_link_default", end_trial_complex=1, end_trial_binder=1
    )
    result = inject_analysis(flow, AnalysisSpec.rmsd(), states=("last",))

    assert result.slices
    assert all(node.link_trajectory == LINK_AUTO for node in result.slices)


# --------------------------------------------------------------------------------------
# Regression: copying into a work_dir that still holds a link from a previous run
# --------------------------------------------------------------------------------------


def test_copy_mode_does_not_write_through_a_stale_link_into_the_source(tmp_path: Path) -> None:
    """A copy-mode re-run must not corrupt the file a previous run's link still aliases.

    ``copy_to`` delegates to ``shutil.copy2``, which opens the destination with
    ``open(dst, "wb")`` and therefore writes *through* an existing symlink into whatever it
    aliases. amberstudio's ``_materialize_single_path`` unlinks a pre-existing destination on
    its symlink branch but not on its copy branch (``baseartifact.py:138-146`` vs
    ``:161-165``), and ``ScopeStateSlice`` always re-runs because ``_try_and_skip`` raises.

    The trigger needs the destination *basename* to collide while the sources differ, which
    happens when the upstream production node re-runs into a fresh directory: the window
    filename is unchanged but the bytes behind it are not.

    Without ``_clear_stale_links`` the second run overwrites ``run_a``'s trajectory with
    ``run_b``'s bytes.
    """
    root = tmp_path / "tree"
    (root / "run").mkdir(parents=True)
    lam = LAMBDAS[0]
    name = f"complex_{SYSNAME}_{lam}.nc"

    # Two upstream production directories, same window filename, different content.
    for upstream, filler in (("run_a", b"A"), ("run_b", b"B")):
        d = root / upstream
        d.mkdir()
        (d / name).write_bytes(filler * PAYLOAD_SIZE)
        (d / f"complex_{SYSNAME}.parm7").write_text("topology\n", encoding="utf-8")
        (d / f"complexref_{SYSNAME}.rst7").write_text("reference\n", encoding="utf-8")

    def container(upstream: str) -> ArtifactContainer:
        d = root / upstream
        return ArtifactContainer(
            SYSNAME,
            [
                ComplexProteinLigandTopology(d / f"complex_{SYSNAME}.parm7"),
                ComplexProteinLigandTrajectoryNCStates(d / name),
                ComplexProteinLigandReferenceRestart(d / f"complexref_{SYSNAME}.rst7"),
            ],
        )

    wnid = "scope_slice_upstream_rerun"

    # Run 1: link mode against run_a.
    linked = Path(
        ScopeStateSlice(wnid=wnid, state=lam, link_trajectory=LINK_ALWAYS)
        .run(container("run_a"), cwd=root / "run", sysname=SYSNAME)["BaseTrajectoryFile"]
        .filepath
    )
    assert linked.is_symlink()
    assert linked.resolve() == (root / "run_a" / name).resolve()

    # Run 2: same wnid/work_dir/basename, copy mode, against run_b.
    copied = Path(
        ScopeStateSlice(wnid=wnid, state=lam, link_trajectory=LINK_NEVER)
        .run(container("run_b"), cwd=root / "run", sysname=SYSNAME)["BaseTrajectoryFile"]
        .filepath
    )

    assert (root / "run_a" / name).read_bytes() == b"A" * PAYLOAD_SIZE, (
        "the previous run's upstream trajectory was overwritten through the stale symlink"
    )
    assert (root / "run_b" / name).read_bytes() == b"B" * PAYLOAD_SIZE
    assert not copied.is_symlink()
    assert copied.read_bytes() == b"B" * PAYLOAD_SIZE


def test_link_mode_after_copy_mode_replaces_the_real_file(slice_tree: Path) -> None:
    """The reverse transition: a stale regular file must be replaced by a relative link."""
    wnid = "scope_slice_copy_then_link"
    copied = _trajectory_path(_run_slice(slice_tree, wnid=wnid, state="first", link_trajectory=LINK_NEVER))
    assert not copied.is_symlink()

    linked = _trajectory_path(_run_slice(slice_tree, wnid=wnid, state="first", link_trajectory=LINK_ALWAYS))
    assert linked.is_symlink()
    assert not os.path.isabs(os.readlink(linked))
    assert linked.read_bytes() == _payload(LAMBDAS[0])
