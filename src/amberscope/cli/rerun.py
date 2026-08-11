"""``scopererun`` -- re-analyse an amberstudio S3 backup and publish the results.

amberscope's first console script.  Two shapes::

    scopererun s3://bucket/backup --out ./rerun --analysis rem --dry-run
    scopererun s3://bucket/backup --out ./rerun --analysis rem \\
               --s3-analysis-url s3://bucket/analysis   # lands under analysis/rerun/

:func:`main` takes ``argv`` so tests can call it directly: ``tests/conftest.py`` puts
``src`` on ``sys.path`` without installing the package, so the console script itself
is not available under pytest.
"""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path
from typing import Optional, Sequence, Union

from amberscope.injection.inject import dual_topology_ligands
from amberscope.injection.spec import AnalysisSpec, LigandTarget

__all__ = (
    "ANALYSIS_PRESETS",
    "build_parser",
    "main",
    "parse_ligand",
    "parse_states",
    "resolve_ligands",
    "resolve_spec",
    "scopererun",
)

logger = logging.getLogger("amberscope.cli.rerun")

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
    parser.add_argument("--group", default=None, help="Restrict to one <sysname>-<hash>-<date> run group.")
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
            "The label is filename-safe ([A-Za-z0-9-]) and rides in every metric name."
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
    execution.add_argument("--max-cores", type=int, default=1, help="Scheduler cores (default: 1).")
    execution.add_argument(
        "--link-trajectory",
        choices=("auto", "always", "never"),
        default="auto",
        help="How ScopeStateSlice materializes the sliced trajectory (default: auto).",
    )
    execution.add_argument("--no-collect", dest="collect", action="store_false", help="Skip the trial collector.")
    execution.add_argument("--no-report", dest="report", action="store_false", help="Skip the trial report.")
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
        a destination that already exists).  Unexpected exceptions propagate.

    Examples
    --------
    >>> main(["s3://bucket/backup", "--out", "/tmp/rerun", "--dry-run"])  # doctest: +SKIP
    0
    """
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    args = build_parser().parse_args(raw_argv)
    _configure_logging(args.verbose)

    # Imported here, not at module scope: the runner pulls in the whole S3 stack, and
    # `--help` must work on an install without the `aws` extra.
    from amberscope.rerun.runner import (
        HAS_S3_SUPPORT,
        MISSING_S3_MSG,
        RerunDestinationExistsError,
        S3BackupAnalysisRunner,
    )
    from amberscope.rerun.keys import UnknownBackupLayoutError

    if not HAS_S3_SUPPORT:
        print(MISSING_S3_MSG, file=sys.stderr)
        return 1

    runner = S3BackupAnalysisRunner(
        s3_backup_url=args.s3_backup_url,
        output_root=args.output_root,
        spec=resolve_spec(args.analysis),
        states=args.states,
        group=args.group,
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
        dry_run=args.dry_run,
        argv=raw_argv,
        node_logger=logger,
    )

    try:
        results = runner.run()
    except (
        RerunDestinationExistsError,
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
        print(
            f"{prefix}{result.group_name}: {len(result.trials)} trial(s), "
            f"flow name {result.flow_name.name!r} (from {result.flow_name.source}), "
            f"staged in {result.cwd}"
            + (f", published to {result.analysis_url}/{result.group_name}" if result.analysis_url else "")
        )
        if result.skipped_trials:
            print(f"  skipped trials: {result.skipped_trials}", file=sys.stderr)
    return 0


def scopererun() -> None:
    """Console-script entry point; see :func:`main`."""
    raise SystemExit(main())
