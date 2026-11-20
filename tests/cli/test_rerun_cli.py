"""``scopererun`` argument handling and its end-to-end dry run.

``main(argv)`` takes an injected argument vector because ``tests/conftest.py`` puts
``src`` on ``sys.path`` without installing the package -- so the console script
declared in ``pyproject.toml`` does not exist under pytest.
"""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Any

import pytest

from amberscope.cli import rerun as cli
from amberscope.injection import AnalysisSpec, LigandTarget
from amberscope.injection.inject import dual_topology_ligands
from amberscope.rerun import runner as rr

from tests.rerun._backup_harness import (
    BUCKET,
    GROUP_NAME,
    PREFIX,
    SYSNAME,
    FakeS3Client,
    FakeS3Mover,
    build_backup_tree,
)

BACKUP_URL = f"s3://{BUCKET}/{PREFIX}"
ANALYSIS_URL = f"s3://{BUCKET}/analysis"


# ---------------------------------------------------------------------------
# Pure argument handling (no S3 needed)
# ---------------------------------------------------------------------------


def test_the_entry_point_is_declared_in_pyproject() -> None:
    text = (Path(__file__).resolve().parents[2] / "pyproject.toml").read_text(encoding="utf-8")
    assert "[project.scripts]" in text
    assert 'scopererun = "amberscope.cli.rerun:scopererun"' in text


def test_parse_states_keeps_the_symbolic_windows_symbolic() -> None:
    assert cli.parse_states("first,last") == ("first", "last")
    assert cli.parse_states("First, LAST") == ("first", "last")


def test_parse_states_converts_lambda_values() -> None:
    assert cli.parse_states("0.0,1.0") == (0.0, 1.0)


@pytest.mark.parametrize("raw", ["", " , ", "middle"])
def test_parse_states_rejects_nonsense(raw: str) -> None:
    with pytest.raises(argparse.ArgumentTypeError):
        cli.parse_states(raw)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("1024", 1024),
        ("0", 0),
        ("50G", 50 * 1024**3),
        ("50GiB", 50 * 1024**3),
        ("50GB", 50 * 1024**3),
        ("50gib", 50 * 1024**3),  # case-insensitive
        ("1.5G", int(1.5 * 1024**3)),
        ("1.5 G", int(1.5 * 1024**3)),  # a literal space, not just the docstring's
        ("2K", 2 * 1024),
        ("2M", 2 * 1024**2),
        ("2T", 2 * 1024**4),
        ("2_000", 2000),  # underscores as a numeric-literal separator
    ],
    ids=[
        "plain-bytes",
        "zero-is-no-cap",
        "binary-G-suffix",
        "GiB-suffix",
        "GB-suffix-still-binary",
        "case-insensitive",
        "fractional",
        "internal-space",
        "K-suffix",
        "M-suffix",
        "T-suffix",
        "underscore-separator",
    ],
)
def test_parse_byte_size_accepts_every_documented_form(raw: str, expected: int) -> None:
    assert cli.parse_byte_size(raw) == expected


@pytest.mark.parametrize(
    "raw",
    ["", "   ", "abc", "-5", "-1G", "G", "50X", "inf", "infinity", "nan", "9e400", "9e400G"],
    ids=[
        "empty",
        "blank",
        "not-a-number",
        "negative-bare",
        "negative-with-suffix",
        "suffix-with-no-mantissa",
        "unknown-suffix",
        "infinity-word",
        "infinity-spelled-out",
        "nan",
        "overflowing-exponent",
        "overflowing-exponent-with-suffix",
    ],
)
def test_parse_byte_size_rejects_nonsense(raw: str) -> None:
    with pytest.raises(argparse.ArgumentTypeError):
        cli.parse_byte_size(raw)


def test_a_non_finite_byte_size_exits_two_instead_of_raising_overflowerror() -> None:
    """``float`` parses "inf" and overflows on a big exponent, and ``int(inf)`` raises
    ``OverflowError`` -- which argparse does *not* catch (it handles only
    ``ArgumentTypeError``/``TypeError``/``ValueError``), so without the finite check
    this escaped as a raw traceback instead of a usage error."""
    with pytest.raises(SystemExit) as excinfo:
        cli.build_parser().parse_args([BACKUP_URL, "--out", "/tmp/x", "--max-total-bytes", "inf"])
    assert excinfo.value.code == 2


def test_parse_byte_size_and_human_bytes_agree_on_the_default_cap() -> None:
    """The flag and the message that reports what it refused must not disagree
    about what "50GiB" means -- both are binary, deliberately."""
    from amberscope.rerun.runner import DEFAULT_MAX_TOTAL_BYTES, human_bytes

    assert cli.parse_byte_size("50GiB") == DEFAULT_MAX_TOTAL_BYTES
    assert human_bytes(DEFAULT_MAX_TOTAL_BYTES) == "50.0 GiB"


def test_resolve_spec_defaults_to_the_default_preset() -> None:
    assert len(cli.resolve_spec([])) == len(AnalysisSpec.default())


def test_resolve_spec_composes_repeated_presets() -> None:
    composed = cli.resolve_spec(["ligand-rmsd", "protein-rmsd"])
    assert len(composed) == len(AnalysisSpec.ligand_rmsd() | AnalysisSpec.protein_rmsd())


def test_every_preset_name_resolves() -> None:
    for name in cli.ANALYSIS_PRESETS:
        assert len(cli.resolve_spec([name])) >= 1


def test_the_parser_defaults_match_the_documented_behaviour() -> None:
    args = cli.build_parser().parse_args([BACKUP_URL, "--out", "/tmp/rerun"])
    assert args.states == ("first", "last")
    assert args.rerun_subprefix == "rerun"
    assert args.allow_overwrite is False
    assert args.need_trajectories is True
    assert args.need_restarts is False
    assert args.strict_layout is True
    assert args.strict_trials is True
    assert args.collect is True
    assert args.report is True
    assert args.target == "protein"


def test_no_rerun_subprefix_opts_out() -> None:
    args = cli.build_parser().parse_args([BACKUP_URL, "--out", "/tmp/x", "--no-rerun-subprefix"])
    assert args.rerun_subprefix is None


def test_repeatable_filters_accumulate() -> None:
    args = cli.build_parser().parse_args(
        [BACKUP_URL, "--out", "/tmp/x", "--trial", "0", "--trial", "2", "--leg", "complex", "--analysis", "rem"]
    )
    assert args.trials == [0, 2]
    assert args.legs == ["complex"]
    assert args.analysis == ["rem"]


def test_group_is_repeatable_and_defaults_to_every_group() -> None:
    default = cli.build_parser().parse_args([BACKUP_URL, "--out", "/tmp/x"])
    assert default.group is None

    repeated = cli.build_parser().parse_args([BACKUP_URL, "--out", "/tmp/x", "--group", "a", "--group", "b"])
    assert repeated.group == ["a", "b"]


def test_exclude_group_is_repeatable_and_defaults_to_none() -> None:
    default = cli.build_parser().parse_args([BACKUP_URL, "--out", "/tmp/x"])
    assert default.exclude_groups is None

    repeated = cli.build_parser().parse_args(
        [BACKUP_URL, "--out", "/tmp/x", "--exclude-group", "a", "--exclude-group", "b"]
    )
    assert repeated.exclude_groups == ["a", "b"]


def test_auto_legs_defaults_to_true_and_the_negative_flips_it() -> None:
    default = cli.build_parser().parse_args([BACKUP_URL, "--out", "/tmp/x"])
    assert default.auto_legs is True

    disabled = cli.build_parser().parse_args([BACKUP_URL, "--out", "/tmp/x", "--no-auto-legs"])
    assert disabled.auto_legs is False


def test_max_total_bytes_defaults_to_none_meaning_take_the_runners_default() -> None:
    """``None`` is "flag not given"; the runner's own default is substituted in
    ``main``, not restated here as a literal that could drift from it."""
    args = cli.build_parser().parse_args([BACKUP_URL, "--out", "/tmp/x"])
    assert args.max_total_bytes is None


def test_max_total_bytes_is_parsed_through_parse_byte_size() -> None:
    args = cli.build_parser().parse_args([BACKUP_URL, "--out", "/tmp/x", "--max-total-bytes", "10GiB"])
    assert args.max_total_bytes == 10 * 1024**3


def test_keep_going_and_fail_fast_default_to_none() -> None:
    args = cli.build_parser().parse_args([BACKUP_URL, "--out", "/tmp/x"])
    assert args.keep_going is None


def test_keep_going_sets_true_and_fail_fast_sets_false() -> None:
    keep_going = cli.build_parser().parse_args([BACKUP_URL, "--out", "/tmp/x", "--keep-going"])
    assert keep_going.keep_going is True

    fail_fast = cli.build_parser().parse_args([BACKUP_URL, "--out", "/tmp/x", "--fail-fast"])
    assert fail_fast.keep_going is False


def test_keep_going_and_fail_fast_are_mutually_exclusive() -> None:
    with pytest.raises(SystemExit) as excinfo:
        cli.build_parser().parse_args([BACKUP_URL, "--out", "/tmp/x", "--keep-going", "--fail-fast"])
    assert excinfo.value.code == 2


def test_keep_going_and_fail_fast_via_main_exits_two(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as excinfo:
        cli.main([BACKUP_URL, "--out", "/tmp/x", "--keep-going", "--fail-fast"])
    assert excinfo.value.code == 2
    assert "not allowed with argument" in capsys.readouterr().err


def test_parse_ligand_splits_on_the_first_equals_only() -> None:
    """A label may not contain ``=``; an MDAnalysis selection very much may."""
    ligand = cli.parse_ligand("lig1=resname L01 and not name H=*")
    assert ligand == LigandTarget(label="lig1", selection="resname L01 and not name H=*")


@pytest.mark.parametrize(
    "raw",
    ["resname L01", "=resname L01", "lig1=", "lig_1=resname L01", "lig@1=resname L01"],
    ids=["no-equals", "empty-label", "empty-selection", "underscore-in-label", "at-sign-in-label"],
)
def test_parse_ligand_rejects_every_malformed_value(raw: str) -> None:
    with pytest.raises(argparse.ArgumentTypeError):
        cli.parse_ligand(raw)


def test_resolve_ligands_dual_topology_expands_to_the_documented_defaults() -> None:
    assert cli.resolve_ligands((), dual_topology=True) == dual_topology_ligands()


def test_resolve_ligands_with_neither_flag_reproduces_the_pre_flag_graph() -> None:
    assert cli.resolve_ligands((), dual_topology=False) == ()


def test_resolve_ligands_passes_through_explicit_ligand_flags() -> None:
    ligands = (LigandTarget(label="lig1", selection="resname L01"),)
    assert cli.resolve_ligands(ligands, dual_topology=False) == ligands


def test_ligand_and_dual_topology_are_mutually_exclusive() -> None:
    with pytest.raises(SystemExit):
        cli.build_parser().parse_args(
            [BACKUP_URL, "--out", "/tmp/x", "--ligand", "lig1=resname L01", "--dual-topology"]
        )


def test_dual_topology_and_ligand_via_main_exits_two(capsys: pytest.CaptureFixture[str]) -> None:
    """The mutually-exclusive group fires through ``argparse.parse_args`` inside
    ``main``, before the runner is ever constructed, and exits 2 -- argparse's own
    usage-error code, distinct from the ``1`` ``main`` returns for an expected
    runtime failure."""
    with pytest.raises(SystemExit) as excinfo:
        cli.main([BACKUP_URL, "--out", "/tmp/x", "--ligand", "lig1=resname L01", "--dual-topology"])
    assert excinfo.value.code == 2
    assert "not allowed with argument" in capsys.readouterr().err


def test_the_cli_defaults_do_not_drift_from_dual_topology_ligands() -> None:
    """A drift guard: ``--dual-topology``'s help text and behavior both promise
    ``dual_topology_ligands()``'s pair. If either side changes independently this
    catches it rather than the two silently disagreeing."""
    ligand1, ligand2 = dual_topology_ligands()
    parser = cli.build_parser()
    dual_topology_help = next(
        action.help
        for action in parser._actions  # noqa: SLF001
        if "--dual-topology" in (action.option_strings or ())
    )
    assert dual_topology_help is not None
    assert ligand1.selection in dual_topology_help
    assert ligand2.selection in dual_topology_help
    assert ligand1.label in dual_topology_help
    assert ligand2.label in dual_topology_help


def test_out_is_required() -> None:
    with pytest.raises(SystemExit):
        cli.build_parser().parse_args([BACKUP_URL])


def test_help_works_without_the_aws_extra(capsys: pytest.CaptureFixture[str]) -> None:
    """``--help`` must not import the S3 stack; the runner is imported inside ``main``."""
    with pytest.raises(SystemExit) as excinfo:
        cli.build_parser().parse_args(["--help"])
    assert excinfo.value.code == 0
    out = capsys.readouterr().out
    assert "ENDPOINT lambda windows" in out
    assert "RunConfigFile" in out


def test_the_missing_boto3_path_names_the_extra(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(rr, "HAS_S3_SUPPORT", False)
    code = cli.main([BACKUP_URL, "--out", "/tmp/rerun"])
    assert code == 1
    assert "pip install amberscope[aws]" in capsys.readouterr().err


def test_the_runner_itself_refuses_to_construct_without_boto3_or_an_injected_client(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The guard the CLI-level test above never actually reaches.

    ``cli.main`` short-circuits on ``HAS_S3_SUPPORT`` before ever constructing an
    ``S3BackupAnalysisRunner``, so the runner's own ``__init__`` guard --
    ``if not HAS_S3_SUPPORT and (s3_client is None or s3_mover is None): raise
    ImportError`` -- is untested from *both* sides: with boto3 installed the branch
    is never taken, and ``tests/rerun/test_runner.py`` skips its whole module when
    boto3 is absent. Monkeypatching the flag exercises it either way, and is exactly
    how the CLI-level test above proves its own branch.
    """
    monkeypatch.setattr(rr, "HAS_S3_SUPPORT", False)
    with pytest.raises(ImportError, match=r"pip install amberscope\[aws\]"):
        rr.S3BackupAnalysisRunner(s3_backup_url=BACKUP_URL, output_root=Path("/tmp/whatever-rerun-out"))
    # Injecting a client/mover is the documented escape hatch and must still work.
    rr.S3BackupAnalysisRunner(
        s3_backup_url=BACKUP_URL,
        output_root=Path("/tmp/whatever-rerun-out"),
        s3_client=object(),
        s3_mover=object(),
    )


# ---------------------------------------------------------------------------
# Driving the runner
# ---------------------------------------------------------------------------


pytest_s3 = pytest.mark.skipif(
    not rr.HAS_S3_SUPPORT,
    reason="amberstudio's S3 stack is unavailable (boto3 not installed)",
)


@pytest.fixture
def patched_runner(monkeypatch: pytest.MonkeyPatch, backup_root: Path) -> list[dict[str, Any]]:
    """Inject the fake client/mover into whatever ``main`` constructs."""
    captured: list[dict[str, Any]] = []
    real_cls = rr.S3BackupAnalysisRunner

    def _factory(**kwargs: Any) -> Any:
        captured.append(kwargs)
        return real_cls(
            **kwargs,
            s3_client=FakeS3Client(backup_root),
            s3_mover=FakeS3Mover(backup_root),
        )

    monkeypatch.setattr(rr, "S3BackupAnalysisRunner", _factory)
    return captured


@pytest_s3
def test_a_dry_run_reports_the_group_and_returns_zero(
    patched_runner: list[dict[str, Any]], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code = cli.main([BACKUP_URL, "--out", str(tmp_path / "rerun"), "--analysis", "rmsd", "--dry-run"])
    assert code == 0
    out = capsys.readouterr().out
    assert GROUP_NAME in out
    assert "[DRY RUN]" in out
    assert "'abfeproduction'" in out


@pytest_s3
def test_the_cli_forwards_every_flag_to_the_runner(patched_runner: list[dict[str, Any]], tmp_path: Path) -> None:
    cli.main(
        [
            BACKUP_URL,
            "--out",
            str(tmp_path / "rerun"),
            "--analysis",
            "rem",
            "--states",
            "first",
            "--trial",
            "0",
            "--leg",
            "complex",
            "--flow-name",
            "myflow",
            "--no-trajectories",
            "--s3-analysis-url",
            ANALYSIS_URL,
            "--no-rerun-subprefix",
            "--allow-overwrite",
            "--no-strict-layout",
            "--no-strict-trials",
            "--max-cores",
            "4",
            "--link-trajectory",
            "never",
            "--no-collect",
            "--no-report",
            "--target",
            "nucleic",
            "--ligand",
            "lig1=resname L01",
            "--ligand",
            "lig2=resname L02",
            "--allow-pooled-ligands",
            "--group",
            GROUP_NAME,
            "--exclude-group",
            "some-other-group",
            "--no-auto-legs",
            "--max-total-bytes",
            "10GiB",
            "--keep-local",
            "--keep-going",
            "--dry-run",
        ]
    )
    kwargs = patched_runner[0]
    assert kwargs["states"] == ("first",)
    assert kwargs["trials"] == [0]
    assert kwargs["legs"] == ["complex"]
    assert kwargs["flow_name"] == "myflow"
    assert kwargs["need_trajectories"] is False
    assert kwargs["s3_analysis_url"] == ANALYSIS_URL
    assert kwargs["rerun_subprefix"] is None
    assert kwargs["allow_overwrite"] is True
    assert kwargs["strict_layout"] is False
    assert kwargs["strict_trials"] is False
    assert kwargs["analysis_max_cores"] == 4
    assert kwargs["link_trajectory"] == "never"
    assert kwargs["collect"] is False
    assert kwargs["report"] is False
    assert kwargs["target"] == "nucleic"
    assert kwargs["keep_local"] is True
    assert kwargs["dry_run"] is True
    # `LigandTarget` is a frozen dataclass, so `==` is structural.
    assert kwargs["ligands"] == (
        LigandTarget(label="lig1", selection="resname L01"),
        LigandTarget(label="lig2", selection="resname L02"),
    )
    assert kwargs["allow_pooled_ligands"] is True
    assert kwargs["group"] == [GROUP_NAME]
    assert kwargs["exclude_groups"] == ["some-other-group"]
    assert kwargs["auto_legs"] is False
    assert kwargs["max_total_bytes"] == 10 * 1024**3
    assert kwargs["keep_going"] is True


@pytest_s3
def test_max_total_bytes_defaults_to_the_runners_default_when_the_flag_is_omitted(
    patched_runner: list[dict[str, Any]], tmp_path: Path
) -> None:
    cli.main([BACKUP_URL, "--out", str(tmp_path / "rerun"), "--dry-run"])
    assert patched_runner[0]["max_total_bytes"] == rr.DEFAULT_MAX_TOTAL_BYTES


@pytest_s3
def test_max_total_bytes_zero_forwards_as_no_cap(patched_runner: list[dict[str, Any]], tmp_path: Path) -> None:
    """``0`` is the documented "no cap" spelling on the CLI; the runner spells the
    same thing ``None``, so ``main`` must translate rather than forward ``0``
    literally."""
    cli.main([BACKUP_URL, "--out", str(tmp_path / "rerun"), "--max-total-bytes", "0", "--dry-run"])
    assert patched_runner[0]["max_total_bytes"] is None


@pytest_s3
def test_the_argv_is_recorded_for_the_captured_script(patched_runner: list[dict[str, Any]], tmp_path: Path) -> None:
    """The captured script object doubles as an overwrite marker, so it has to carry
    the exact invocation."""
    argv = [BACKUP_URL, "--out", str(tmp_path / "rerun"), "--dry-run"]
    cli.main(argv)
    assert patched_runner[0]["argv"] == argv


@pytest_s3
def test_an_expected_failure_returns_one_rather_than_a_traceback(
    patched_runner: list[dict[str, Any]], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code = cli.main([BACKUP_URL, "--out", str(tmp_path / "rerun"), "--states", "0.5", "--analysis", "rmsd"])
    assert code == 1
    assert "scopererun:" in capsys.readouterr().err


@pytest_s3
def test_a_sweep_over_the_byte_cap_returns_one_naming_the_flag(
    patched_runner: list[dict[str, Any]], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """``RerunTooLargeError`` is caught at the CLI boundary exactly like the other
    four expected-failure types."""
    code = cli.main([BACKUP_URL, "--out", str(tmp_path / "rerun"), "--analysis", "rmsd", "--max-total-bytes", "1"])
    assert code == 1
    err = capsys.readouterr().err
    assert "scopererun:" in err
    assert "--max-total-bytes 1" in err


@pytest_s3
def test_keep_going_end_to_end_reports_the_failed_unit_and_returns_one(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The one thing ``main`` must not get wrong: a ``keep_going`` sweep does not
    raise, so ``runner.failures`` -- checked *after* ``run()`` returns -- is the
    only thing standing between "some edges failed" and exit code ``0``."""
    from tests.rerun._backup_harness import write_source_files

    root = tmp_path / "bucket"
    source = write_source_files(tmp_path / "_originals")
    good = f"{SYSNAME}-aaaaaaaa-2026-06-30"
    bad = f"{SYSNAME}-bbbbbbbb-2026-06-30"
    build_backup_tree(root, source, group_name=good, trials=(0,))
    build_backup_tree(root, source, group_name=bad, trials=(0,))

    real_cls = rr.S3BackupAnalysisRunner

    def _factory(**kwargs: Any) -> Any:
        return real_cls(**kwargs, s3_client=FakeS3Client(root), s3_mover=FakeS3Mover(root, drop=(bad,)))

    monkeypatch.setattr(rr, "S3BackupAnalysisRunner", _factory)

    code = cli.main([BACKUP_URL, "--out", str(tmp_path / "rerun"), "--analysis", "rmsd"])
    assert code == 1
    out, err = capsys.readouterr()
    assert good in out
    assert "1 of 2 group/partition unit(s) failed" in err
    assert bad in err


@pytest_s3
def test_an_unknown_group_returns_one(
    patched_runner: list[dict[str, Any]], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code = cli.main([BACKUP_URL, "--out", str(tmp_path / "rerun"), "--group", "nope", "--dry-run"])
    assert code == 1


@pytest_s3
def test_an_existing_destination_returns_one_naming_the_escape_hatch(
    patched_runner: list[dict[str, Any]], backup_root: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """``RerunDestinationExistsError`` is caught at the CLI boundary too.

    ``main`` only ever exercised ``ValueError`` (bad ``--states``) and ``KeyError``
    (unknown ``--group``) out of the five exception types it catches; the overwrite
    guard -- the whole point of the ``rerun/`` sub-prefix and the pre-flight check --
    was never driven end to end through the console script.
    """
    existing = backup_root / "analysis" / "rerun" / GROUP_NAME / f"scope_trial_collect-{GROUP_NAME}"
    existing.mkdir(parents=True)
    (existing / "scope-trial-summary_jmc28.csv.tar.zst").write_bytes(b"previous run")

    code = cli.main(
        [
            BACKUP_URL,
            "--out",
            str(tmp_path / "rerun"),
            "--analysis",
            "rmsd",
            "--s3-analysis-url",
            f"s3://{BUCKET}/analysis",
        ]
    )
    assert code == 1
    err = capsys.readouterr().err
    assert "scopererun:" in err
    assert "--allow-overwrite" in err


@pytest_s3
def test_keep_local_is_off_by_default(patched_runner: list[dict[str, Any]], tmp_path: Path) -> None:
    """The behaviour change: an operator who passes nothing gets the reap."""
    cli.main([BACKUP_URL, "--out", str(tmp_path / "rerun"), "--analysis", "rmsd", "--dry-run"])
    assert patched_runner[0]["keep_local"] is False


@pytest_s3
def test_a_retained_tree_is_reported_as_retained(
    patched_runner: list[dict[str, Any]], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Without an ``--s3-analysis-url`` the retained tree holds the only copy of the
    analysis, so the summary line has to say where it is rather than claim a removal.

    The harness trajectories are placeholders, so the RMSD nodes fail. Since amberstudio
    d618ef05 that surfaces as ``PipelineRunError``: the unit is kept as a *partial*
    result (it has no uploader to vouch for), its failures are listed, and the exit
    code is ``1`` instead of the clean ``0`` the masked failures used to produce."""
    code = cli.main([BACKUP_URL, "--out", str(tmp_path / "rerun"), "--analysis", "rmsd", "--max-cores", "1"])
    assert code == 1
    out, err = capsys.readouterr()
    assert "retained in" in out
    assert "of downloads" in out
    assert "partial:" in err
    assert "published a partial analysis" in err


def test_the_max_cores_default_can_schedule_the_default_analysis() -> None:
    """The trip wire for the trap this default exists to close.

    `_contacts` is `@requires("protein", "ligand")`, so `--analysis default` puts a
    ProLIF node declaring `compute=ResourceRequest(cores=AnalysisSpec.contacts_cores)`
    on every **complex** leg.  The scheduler refuses a request that can never fit its
    `max_cores` -- taking the whole unit with it, while every binder leg (no protein,
    factory gated out) publishes normally and the sweep looks two-thirds successful.

    Both defaults derive from `contacts_cores`, so this asserts the derivation
    rather than a literal: raising that knob without raising the budget re-arms the
    trap, and this fails when it does.
    """
    args = cli.build_parser().parse_args([BACKUP_URL, "--out", "/tmp/x"])
    assert args.max_cores == cli.DEFAULT_MAX_CORES
    assert args.max_cores >= AnalysisSpec.contacts_cores


@pytest_s3
def test_the_cli_and_runner_defaults_for_max_cores_agree() -> None:
    """Two spellings of one default; a library caller must not get the broken one."""
    from amberscope.rerun.runner import DEFAULT_ANALYSIS_MAX_CORES

    assert cli.DEFAULT_MAX_CORES == DEFAULT_ANALYSIS_MAX_CORES
