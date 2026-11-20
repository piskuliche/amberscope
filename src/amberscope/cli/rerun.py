"""``scopererun`` -- re-analyse an amberstudio S3 backup and publish the results.

amberscope's first console script.  Three shapes::

    scopererun s3://bucket/backup --out ./rerun --analysis rem --dry-run
    scopererun s3://bucket/backup --out ./rerun --analysis rem \\
               --s3-analysis-url s3://bucket/analysis   # lands under analysis/rerun/
    scopererun s3://bucket/campaign --out ./rerun --dual-topology \\
               --s3-analysis-url s3://bucket/analysis   # every edge, every leg

The third is a whole-campaign sweep: one pipeline per ``(run group x leg partition)``,
which for a 24-edge CBFE campaign is 72 of them.  ``--max-total-bytes`` bounds it
before anything is downloaded, and ``--keep-going`` (on by default for a sweep) stops
one bad edge from discarding the rest.

:func:`main` takes ``argv`` so tests can call it directly: ``tests/conftest.py`` puts
``src`` on ``sys.path`` without installing the package, so the console script itself
is not available under pytest.
"""

from __future__ import annotations

import argparse
import logging
import math
import sys
from pathlib import Path
from typing import Optional, Sequence, Union

from amberscope.injection.inject import dual_topology_ligands
from amberscope.injection.spec import AnalysisSpec, LigandTarget

__all__ = (
    "ANALYSIS_PRESETS",
    "DEFAULT_MAX_CORES",
    "build_parser",
    "main",
    "parse_byte_size",
    "parse_ligand",
    "parse_states",
    "resolve_ligands",
    "resolve_spec",
    "scopererun",
)

logger = logging.getLogger("amberscope.cli.rerun")

#: ``--max-cores`` default; mirrors ``runner.DEFAULT_ANALYSIS_MAX_CORES``.
#:
#: Derived from the same source rather than imported, because importing it would pull
#: the whole S3 stack into ``build_parser`` and ``--help`` must work on an install
#: without the ``aws`` extra -- the same reason ``--max-total-bytes`` defaults to
#: ``None`` here and takes the runner's value in :func:`main`. That trick does not
#: work for this flag: ``None`` is a legitimate-looking core count and would have to
#: be special-cased at every read. Deriving both ends from
#: ``AnalysisSpec.contacts_cores`` is what keeps them from drifting;
#: ``test_the_max_cores_default_can_schedule_the_default_analysis`` is the trip wire.
DEFAULT_MAX_CORES: int = AnalysisSpec.contacts_cores

#: ``--analysis`` values, mapped onto :class:`AnalysisSpec` presets.  Composed with
#: ``|`` when given more than once, exactly as a library caller would.
ANALYSIS_PRESETS = {
    "default": AnalysisSpec.default,
    "rmsd": AnalysisSpec.rmsd,
    "ligand-rmsd": AnalysisSpec.ligand_rmsd,
    "protein-rmsd": AnalysisSpec.protein_rmsd,
    "binding-site-rmsd": AnalysisSpec.binding_site_rmsd,
    "rmsf": AnalysisSpec.rmsf,
    "hbonds": AnalysisSpec.hbonds,
    "contacts": AnalysisSpec.contacts,
    "bridges": AnalysisSpec.bridges,
    "dihedrals": AnalysisSpec.dihedrals,
    "rem": AnalysisSpec.rem,
    "report": AnalysisSpec.report,
}


def parse_states(raw: str) -> tuple[Union[str, float], ...]:
    """Parse a ``--states`` value into the tuple ``inject_analysis`` wants.

    Parameters
    ----------
    raw : str
        Comma-separated, e.g. ``"first,last"`` or ``"0.00000,1.00000"``.

    Returns
    -------
    tuple[str or float, ...]
        ``"first"``/``"last"`` stay symbolic; everything else becomes a float.

    Raises
    ------
    argparse.ArgumentTypeError
        On an empty list or an unparseable entry.

    Examples
    --------
    >>> parse_states("first,last")
    ('first', 'last')
    >>> parse_states("0.0, 1.0")
    (0.0, 1.0)
    """
    entries = [item.strip() for item in raw.split(",") if item.strip()]
    if not entries:
        raise argparse.ArgumentTypeError("--states must name at least one window.")
    states: list[Union[str, float]] = []
    for entry in entries:
        if entry.lower() in ("first", "last"):
            states.append(entry.lower())
            continue
        try:
            states.append(float(entry))
        except ValueError as exc:
            raise argparse.ArgumentTypeError(
                f"--states entry {entry!r} is neither 'first', 'last', nor a lambda value."
            ) from exc
    return tuple(states)


#: Multipliers ``parse_byte_size`` accepts, all **binary**.
#:
#: Binary rather than decimal so the flag and
#: :func:`~amberscope.rerun.runner.human_bytes` -- which reports what the flag
#: refused -- cannot disagree about what "50G" means.
_BYTE_SUFFIXES: dict[str, int] = {"": 1, "K": 1024, "M": 1024**2, "G": 1024**3, "T": 1024**4}


def parse_byte_size(raw: str) -> int:
    """Parse a ``--max-total-bytes`` value into a byte count.

    A whole-campaign budget is a ten-digit number, and a flag whose only accepted
    spelling is ten digits is a flag people get wrong: ``50G``, ``50GiB`` and
    ``50GB`` all mean :math:`50 \\times 1024^3` here.

    Parameters
    ----------
    raw : str
        A non-negative number, optionally suffixed with ``K``/``M``/``G``/``T`` and
        an ignored ``i`` and/or ``B``.  ``0`` means "no cap".

    Returns
    -------
    int
        The byte count; ``0`` for no cap.

    Raises
    ------
    argparse.ArgumentTypeError
        On an unparseable or negative value.

    Examples
    --------
    >>> parse_byte_size("1024")
    1024
    >>> parse_byte_size("50GiB") == 50 * 1024**3
    True
    >>> parse_byte_size("1.5 G") == 1610612736
    True
    >>> parse_byte_size("0")
    0
    """
    text = raw.strip().replace("_", "").replace(" ", "").upper()
    # `rstrip` over both tails, so "GIB", "GB", "GI" and "G" all reduce to "G". The
    # mantissa is digits only by then, so nothing of it can be eaten.
    text = text.rstrip("B").rstrip("I")
    if not text:
        raise argparse.ArgumentTypeError(f"--max-total-bytes {raw!r} is empty; give a byte count, e.g. 50GiB or 0.")

    suffix = text[-1] if text[-1] in _BYTE_SUFFIXES else ""
    mantissa = text[: len(text) - len(suffix)]
    try:
        value = float(mantissa)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(
            f"--max-total-bytes {raw!r} is not a byte count. Give a number, optionally suffixed "
            f"with one of {', '.join(name for name in _BYTE_SUFFIXES if name)} (binary multiples), "
            "e.g. '50GiB'. Use 0 for no cap."
        ) from exc
    if value < 0:
        raise argparse.ArgumentTypeError(f"--max-total-bytes {raw!r} is negative; use 0 for no cap.")
    # `float` accepts "inf"/"infinity" and overflows silently on a big exponent ("9e400"),
    # and `int(inf)` raises OverflowError -- which argparse does NOT catch (it handles only
    # ArgumentTypeError/TypeError/ValueError), so it would escape as a raw traceback. NaN
    # already lands on ValueError from `int()`, hence the explicit finite check here.
    if not math.isfinite(value):
        raise argparse.ArgumentTypeError(f"--max-total-bytes {raw!r} is not a finite byte count; use 0 for no cap.")
    return int(value * _BYTE_SUFFIXES[suffix])


def parse_ligand(raw: str) -> LigandTarget:
    """Parse one ``--ligand label=selection`` value into a :class:`LigandTarget`.

    Split on the **first** ``=`` only: a label may not contain one
    (``validate_analysis_label`` allows ``[A-Za-z0-9-]`` alone), while an MDAnalysis
    selection very much may -- ``resname L01 and not name H=*`` would otherwise be
    truncated in silence.

    All validation is ``LigandTarget``'s; this only re-raises it as the exception
    argparse knows how to turn into a usage error and exit 2, rather than a
    traceback.

    Parameters
    ----------
    raw : str
        ``"<label>=<mdanalysis selection>"``, e.g. ``"lig1=resname L01"``.

    Returns
    -------
    LigandTarget

    Raises
    ------
    argparse.ArgumentTypeError
        On a missing ``=``, an empty or unsafe label, or an empty selection.

    Examples
    --------
    >>> parse_ligand("lig1=resname L01")
    LigandTarget(label='lig1', selection='resname L01', binding_site_selection=None)
    """
    label, separator, selection = raw.partition("=")
    if not separator:
        raise argparse.ArgumentTypeError(
            f"--ligand {raw!r} must be '<label>=<mdanalysis selection>', e.g. 'lig1=resname L01'. "
            "Quote it: the selection contains spaces."
        )
    try:
        return LigandTarget(label=label.strip(), selection=selection.strip())
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"--ligand {raw!r}: {exc}") from exc


def resolve_ligands(ligands: Sequence[LigandTarget], dual_topology: bool) -> tuple[LigandTarget, ...]:
    """Resolve the two mutually exclusive ligand flags into one list.

    Mirrors :func:`resolve_spec`: argparse produces the raw pieces, one function
    turns them into the value the runner takes.

    Parameters
    ----------
    ligands : Sequence[LigandTarget]
        Whatever ``--ligand`` accumulated; empty when it was never given.
    dual_topology : bool
        ``--dual-topology``, which expands to
        :func:`~amberscope.injection.inject.dual_topology_ligands` -- the same pair
        a live ``inject_dual_topology_analysis`` builds, so a rerun's node ids (and
        therefore its S3 keys) match the live run's.

    Returns
    -------
    tuple[LigandTarget, ...]
        Empty when neither flag was given, which reproduces the pre-flag graph.

    Examples
    --------
    >>> [ligand.selection for ligand in resolve_ligands((), True)]
    ['resname L01', 'resname L02']
    >>> resolve_ligands((), False)
    ()
    """
    if dual_topology:
        return dual_topology_ligands()
    return tuple(ligands)


def resolve_spec(names: Sequence[str]) -> AnalysisSpec:
    """Compose one :class:`AnalysisSpec` out of ``--analysis`` preset names.

    Parameters
    ----------
    names : Sequence[str]
        Keys of :data:`ANALYSIS_PRESETS`.  Empty means ``("default",)``.

    Returns
    -------
    AnalysisSpec

    Examples
    --------
    >>> len(resolve_spec(["ligand-rmsd"]))
    1
    """
    selected = list(names) or ["default"]
    spec: Optional[AnalysisSpec] = None
    for name in selected:
        preset = ANALYSIS_PRESETS[name]()
        spec = preset if spec is None else spec | preset
    assert spec is not None  # `selected` is never empty
    return spec


def build_parser() -> argparse.ArgumentParser:
    """Build the ``scopererun`` argument parser.

    Returns
    -------
    argparse.ArgumentParser
    """
    parser = argparse.ArgumentParser(
        prog="scopererun",
        description=(
            "Re-run trajectory and replica-exchange analysis over an amberstudio S3 backup, "
            "and publish the results in the same shape a live run's s3_analysis_url produces."
        ),
        epilog=(
            "Notes:\n"
            "  * A backup only carries the ENDPOINT lambda windows, so --states may name\n"
            "    'first'/'last' or an endpoint lambda, never an intermediate one.\n"
            "  * A backup carries no RunConfigFile, so timask/scmask are unrecoverable.\n"
            "  * A dual-topology EDGE (a sysname with '~') needs --dual-topology or --ligand:\n"
            "    without one, every ligand-scoped analysis falls back to 'resname LIG' and\n"
            "    matches no atoms. The check runs on --dry-run, before anything is downloaded.\n"
            "  * --s3-analysis-url publishes under a 'rerun/' sub-prefix by default, so a\n"
            "    rerun cannot silently merge into a live run's output.\n"
            "  * A CBFE selection mixing the dual-topology complex leg with binder_src /\n"
            "    binder_dst is split into one run per ligand-coherent partition, publishing\n"
            "    under rerun/, rerun_binder_src/ and rerun_binder_dst/. --no-auto-legs\n"
            "    refuses it instead.\n"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("s3_backup_url", metavar="S3_BACKUP_URL", help="s3://bucket/prefix holding the backup.")
    parser.add_argument(
        "--out",
        "-o",
        dest="output_root",
        required=True,
        type=Path,
        help="Local directory to stage run groups into.",
    )
    parser.add_argument(
        "--analysis",
        action="append",
        default=[],
        choices=sorted(ANALYSIS_PRESETS),
        help="Analysis preset; repeatable, composed with `|`. Default: default.",
    )
    parser.add_argument(
        "--states",
        type=parse_states,
        default=("first", "last"),
        help="Comma-separated lambda windows to analyse (default: first,last).",
    )
    parser.add_argument(
        "--group",
        action="append",
        default=None,
        help="Restrict to this <sysname>-<hash>-<date> run group; repeatable. Default: every group found.",
    )
    parser.add_argument(
        "--exclude-group",
        dest="exclude_groups",
        action="append",
        default=None,
        metavar="GROUP",
        help="Skip this run group; repeatable, applied after --group. Use it to resume a partial sweep.",
    )
    parser.add_argument(
        "--trial",
        dest="trials",
        action="append",
        type=int,
        default=None,
        help="Restrict to this trial number; repeatable.",
    )
    parser.add_argument(
        "--leg",
        dest="legs",
        action="append",
        default=None,
        help="Restrict to this leg (complex, binder, binder_src, binder_dst); repeatable.",
    )
    parser.add_argument(
        "--flow-name",
        default=None,
        help="Override the producing flow name instead of recovering it from the backup.",
    )
    parser.add_argument(
        "--target",
        choices=("protein", "nucleic"),
        default="protein",
        help="Complex artifact family (a backup carries no RunConfigFile). Default: protein.",
    )

    fetch_group = parser.add_argument_group("what to fetch")
    fetch_group.add_argument(
        "--no-trajectories",
        dest="need_trajectories",
        action="store_false",
        help="Skip every endpoint .nc -- the cheap path for a replica-exchange-only rerun.",
    )
    fetch_group.add_argument(
        "--with-restarts",
        dest="need_restarts",
        action="store_true",
        help="Also fetch the dedicated per-lambda .rst7 nodes (they collide with the bulk node's).",
    )

    publish_group = parser.add_argument_group("publishing")
    publish_group.add_argument(
        "--s3-analysis-url",
        default=None,
        help="Publish the analysis output here. Omit to analyse without publishing.",
    )
    publish_group.add_argument(
        "--rerun-subprefix",
        default="rerun",
        help="Sub-prefix appended to --s3-analysis-url (default: rerun).",
    )
    publish_group.add_argument(
        "--no-rerun-subprefix",
        dest="rerun_subprefix",
        action="store_const",
        const=None,
        help="Publish straight into --s3-analysis-url. This WILL collide with a live run's keys.",
    )
    publish_group.add_argument(
        "--allow-overwrite",
        action="store_true",
        help="Skip the pre-flight check that refuses a destination which already holds objects.",
    )

    ligand_group = parser.add_argument_group(
        "dual-topology edges",
        description=(
            "A backup carries no RunConfigFile, so timask/scmask are unrecoverable and the "
            "transforming ligands have to be named here. Without one of these, every ligand-scoped "
            "analysis on an edge falls back to the ABFE default 'resname LIG' and matches no atoms."
        ),
    )
    ligand_choice = ligand_group.add_mutually_exclusive_group()
    ligand_choice.add_argument(
        "--ligand",
        dest="ligands",
        action="append",
        type=parse_ligand,
        default=[],
        metavar="LABEL=SELECTION",
        help=(
            'Analyse this ligand, labeled. Repeatable; quote it: --ligand "lig1=resname L01". '
            "The label is filename-safe ([A-Za-z0-9-]) and rides in every metric name. "
            "Order matters when --auto-legs partitions a CBFE selection: the ligands are matched "
            "to the single-ligand legs POSITIONALLY, first to binder_src and second to binder_dst. "
            "A third and beyond reach the dual-topology leg only."
        ),
    )
    ligand_choice.add_argument(
        "--dual-topology",
        action="store_true",
        help='Shorthand for --ligand "lig1=resname L01" --ligand "lig2=resname L02" (RBFE).',
    )
    ligand_group.add_argument(
        "--allow-pooled-ligands",
        action="store_true",
        help="Analyse an edge with no --ligand anyway, pooling both ligands into one unlabeled series.",
    )

    sweep = parser.add_argument_group(
        "campaign sweeps",
        description=(
            "One invocation over a campaign prefix runs one pipeline per (run group x leg "
            "partition) -- 72 of them for a 24-edge CBFE campaign, since its complex leg is "
            "dual-topology while binder_src/binder_dst each hold one ligand. These bound it."
        ),
    )
    sweep.add_argument(
        "--auto-legs",
        dest="auto_legs",
        action="store_true",
        default=True,
        help="Split a mixed dual-topology/single-ligand leg selection into ligand-coherent runs (default).",
    )
    sweep.add_argument(
        "--no-auto-legs",
        dest="auto_legs",
        action="store_false",
        help="Refuse such a selection instead of splitting it -- the pre-sweep behaviour.",
    )
    sweep.add_argument(
        "--max-total-bytes",
        type=parse_byte_size,
        default=None,
        metavar="SIZE",
        help=(
            "Abort if the whole invocation would download more than this (default: 50GiB). "
            "Accepts 50GiB / 50G / a plain byte count; 0 removes the cap. Checked after "
            "planning every group and partition, so --dry-run reports it too."
        ),
    )
    keep_going = sweep.add_mutually_exclusive_group()
    keep_going.add_argument(
        "--keep-going",
        dest="keep_going",
        action="store_const",
        const=True,
        default=None,
        help="Carry on after a failed group/partition (default for a multi-unit sweep). Exits 1 at the end.",
    )
    keep_going.add_argument(
        "--fail-fast",
        dest="keep_going",
        action="store_const",
        const=False,
        help="Stop at the first failed group/partition (default when there is only one).",
    )

    strictness = parser.add_argument_group("strictness")
    strictness.add_argument(
        "--no-strict-layout",
        dest="strict_layout",
        action="store_false",
        help="Warn instead of raising on a node directory matching neither convention.",
    )
    strictness.add_argument(
        "--no-strict-trials",
        dest="strict_trials",
        action="store_false",
        help="Skip instead of raising on a staged trial missing a topology or trajectory.",
    )

    execution = parser.add_argument_group("execution")
    execution.add_argument(
        "--max-cores",
        type=int,
        default=DEFAULT_MAX_CORES,
        help=(
            f"Scheduler cores (default: {DEFAULT_MAX_CORES}). Must be at least "
            "AnalysisSpec.contacts_cores, or the ProLIF contacts node -- which `--analysis "
            "default` includes on every complex leg with compute=ResourceRequest(cores=4) -- can "
            "never be scheduled and the scheduler refuses the whole unit."
        ),
    )
    execution.add_argument(
        "--link-trajectory",
        choices=("auto", "always", "never"),
        default="auto",
        help="How ScopeStateSlice materializes the sliced trajectory (default: auto).",
    )
    execution.add_argument("--no-collect", dest="collect", action="store_false", help="Skip the trial collector.")
    execution.add_argument("--no-report", dest="report", action="store_false", help="Skip the trial report.")
    execution.add_argument(
        "--keep-local",
        action="store_true",
        help=(
            "Keep every staged tree under --out. By default each group/partition is removed once its "
            "analysis is verified at the destination, which is what bounds a campaign sweep to one "
            "unit's worth of disk instead of the whole ~90 GB backup. Downloads are always dropped; "
            "analysis output is kept whenever it could not be verified in S3."
        ),
    )
    execution.add_argument(
        "--dry-run",
        action="store_true",
        help="Index and plan only: download nothing, launch nothing.",
    )
    execution.add_argument("-v", "--verbose", action="count", default=0, help="-v for INFO, -vv for DEBUG.")

    return parser


def _configure_logging(verbosity: int) -> None:
    """Send INFO/DEBUG progress to stderr according to ``-v`` count."""
    level = logging.WARNING
    if verbosity == 1:
        level = logging.INFO
    elif verbosity >= 2:
        level = logging.DEBUG
    logging.basicConfig(level=level, format="%(levelname)s %(name)s: %(message)s", stream=sys.stderr)


def main(argv: Optional[Sequence[str]] = None) -> int:
    """Run ``scopererun``.

    Parameters
    ----------
    argv : Sequence[str], optional
        Argument vector **without** the program name.  ``None`` reads
        ``sys.argv[1:]``.  Injectable because ``tests/conftest.py`` puts ``src`` on
        ``sys.path`` without installing, so the console script does not exist under
        pytest.

    Returns
    -------
    int
        ``0`` on success, ``1`` on an expected failure (bad layout, missing objects,
        a destination that already exists, a sweep bigger than ``--max-total-bytes``)
        **or** when any group/partition failed under ``--keep-going``.  Unexpected
        exceptions propagate.

    Examples
    --------
    >>> main(["s3://bucket/backup", "--out", "/tmp/rerun", "--dry-run"])  # doctest: +SKIP
    0
    """
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    args = build_parser().parse_args(raw_argv)
    _configure_logging(args.verbose)

    # Imported here, not at module scope: the runner pulls in the whole S3 stack, and
    # `--help` must work on an install without the `aws` extra. `DEFAULT_MAX_TOTAL_BYTES`
    # comes from here too, rather than being restated as a literal argparse default that
    # would then drift from the runner's own.
    from amberscope.rerun.runner import (
        DEFAULT_MAX_TOTAL_BYTES,
        HAS_S3_SUPPORT,
        MISSING_S3_MSG,
        RerunDestinationExistsError,
        RerunTooLargeError,
        S3BackupAnalysisRunner,
        human_bytes,
    )
    from amberscope.rerun.keys import UnknownBackupLayoutError

    if not HAS_S3_SUPPORT:
        print(MISSING_S3_MSG, file=sys.stderr)
        return 1

    # `None` is "flag not given" (take the runner's default); `0` is the explicit
    # "no cap", which the runner spells `None`.
    max_total_bytes = DEFAULT_MAX_TOTAL_BYTES if args.max_total_bytes is None else args.max_total_bytes

    runner = S3BackupAnalysisRunner(
        s3_backup_url=args.s3_backup_url,
        output_root=args.output_root,
        spec=resolve_spec(args.analysis),
        states=args.states,
        group=args.group,
        exclude_groups=args.exclude_groups,
        trials=args.trials,
        legs=args.legs,
        flow_name=args.flow_name,
        need_trajectories=args.need_trajectories,
        need_restarts=args.need_restarts,
        s3_analysis_url=args.s3_analysis_url,
        rerun_subprefix=args.rerun_subprefix,
        allow_overwrite=args.allow_overwrite,
        strict_layout=args.strict_layout,
        strict_trials=args.strict_trials,
        target=args.target,
        analysis_max_cores=args.max_cores,
        collect=args.collect,
        report=args.report,
        link_trajectory=args.link_trajectory,
        ligands=resolve_ligands(args.ligands, args.dual_topology),
        allow_pooled_ligands=args.allow_pooled_ligands,
        auto_legs=args.auto_legs,
        max_total_bytes=max_total_bytes or None,
        keep_local=args.keep_local,
        keep_going=args.keep_going,
        dry_run=args.dry_run,
        argv=raw_argv,
        node_logger=logger,
    )

    try:
        results = runner.run()
    except (
        RerunDestinationExistsError,
        RerunTooLargeError,
        UnknownBackupLayoutError,
        FileNotFoundError,
        # `BackupIndex.group_for` raises KeyError for an unknown `--group`, naming
        # what is available -- a user error, not a bug, so it gets an exit code
        # rather than a traceback.
        KeyError,
        ValueError,
    ) as exc:
        print(f"scopererun: {exc}", file=sys.stderr)
        return 1

    for result in results:
        prefix = "[DRY RUN] " if not result.launched else ""
        # A retained tree has to be as visible as a removed one: without an
        # --s3-analysis-url it holds the only copy of the analysis, and after a failed
        # verification it is the evidence.
        if not result.launched:
            local = f"staged in {result.cwd}"
        elif result.local_removed:
            local = f"removed {result.cwd} (freed {human_bytes(result.freed_bytes)})"
        else:
            local = f"retained in {result.cwd} (freed {human_bytes(result.freed_bytes)} of downloads)"
        print(
            f"{prefix}{result.unit_key}: {len(result.trials)} trial(s), "
            f"flow name {result.flow_name.name!r} (from {result.flow_name.source}), "
            f"{local}" + (f", published to {result.analysis_url}/{result.group_name}" if result.analysis_url else "")
        )
        if result.skipped_trials:
            print(f"  skipped trials: {result.skipped_trials}", file=sys.stderr)
        if result.node_failures:
            print(f"  partial: {len(result.node_failures)} worknode failure(s):", file=sys.stderr)
            for line in result.node_failures:
                print(f"    - {line}", file=sys.stderr)

    # A keep-going sweep does not raise, so the failures are the only thing standing
    # between "23 of 24 edges published" and an exit code that says everything is fine.
    if runner.failures:
        total = len(results) + len(runner.failures)
        print(f"scopererun: {len(runner.failures)} of {total} group/partition unit(s) failed:", file=sys.stderr)
        for failure in runner.failures:
            print(f"  - {failure.unit}: {failure.error}", file=sys.stderr)
        return 1
    # A partial unit published what it could, but an analysis node failed: not a clean run.
    partial = [result.unit_key for result in results if result.node_failures]
    if partial:
        print(
            f"scopererun: {len(partial)} unit(s) published a partial analysis: {', '.join(partial)}",
            file=sys.stderr,
        )
        return 1
    return 0


def scopererun() -> None:
    """Console-script entry point; see :func:`main`."""
    raise SystemExit(main())
