"""Materialize a fetched backup as a ``Pipeline``-shaped directory tree.

Layout
------

::

    <stage_root>/<sys>-<H>-<D>[/<part>]/ # Pipeline.cwd
      <sys>/                             # THE one system dir, named for the ORIGINAL sysname
        artifactmap.yaml
        __seed__/                        # one topology + trajectory (+ restarts, ref, remlog)
      __trials__/                        # invisible to scan_system_dirs
        t0_complex/  t1_complex/  t0_binder/ ...

``<part>`` is present only when one run group is split into ligand-coherent leg
partitions (:func:`~amberscope.rerun.ligands.partition_legs_for_ligands`), which a
CBFE campaign sweep does and nothing else does.  It is a *separate tree*, not a
shared one with per-partition subdirectories inside it: ``scope_trial_collect`` and
``scope_trial_report`` are fixed node ids carrying no leg component, so two
partitions sharing a ``cwd`` would collide on disk exactly as they would in S3.
Partitions select disjoint legs, so nothing is downloaded or seeded twice.

This shape is chosen against four hard constraints of the platform, and every one of
them is the reason for exactly one thing above.

``Pipeline.root`` **flattens**
    ``WorkNodeDummy(link_output_files=True)`` symlinks every starting artifact -- and
    every member of every ``BaseStatesFile`` -- into one directory
    (``amberstudio/src/amberstudio/worknodes/helpernodes.py:70-100``).  Per-trial
    payload has identical basenames across trials, so if it were a starting artifact
    the trials would silently overwrite each other.  Keeping it in ``__trials__``,
    where only :class:`~amberscope.worknodes.rerunsource.ScopeRerunSource` reads it,
    means only the seed ever reaches ``root``.

``scan_system_dirs`` **skips** ``__*``
    ``amberstudio/src/amberstudio/pipeline.py:429-457``.  That is what makes
    ``__trials__`` invisible, and it is also why the system directory is named for
    the *original* sysname: that name already passed the same scanner during the
    live run (no underscores, not ``rbfe``, not dot-prefixed).

``SystemDirOK`` needs a **structure or a trajectory**
    ``pipeline.py:51-75``.  A remlog-only directory is rejected, so the seed always
    carries a trajectory even for a replica-exchange-only rerun.

The filename-scan fallback is **unsafe** here
    ``pipeline.py:532-544`` does not catch ``MissingTagsError`` /
    ``NonmatchingTagsError``, instantiates ``.mdout`` with ``check=True``, and would
    resolve a bare ``<lambda>.rst7`` to the *single-file* class rather than the
    ``*States`` one.  So ``artifactmap.yaml`` is **mandatory** and acts as an
    **allow-list**: it declares topology, trajectory, restarts, reference and
    remlog, and deliberately leaves ``.mdout``, ``.mdin``, ``lambda.sch``,
    ``*.groupfile`` and ``rest.in`` undeclared.  Those are staged into
    ``__trials__`` -- where nothing resolves them by filename -- and read directly by
    ``ScopeRerunSource``.

The map is written with ``ArtifactMap(...).write()`` rather than by shelling out to
``artisan``.  Because the backup node id was parsed, every file's *role* is already
known, so class selection is a lookup rather than a heuristic.  The guard rail is
:func:`assert_candidate_class`: the chosen class must appear in
``ArtifactRegistry.candidate_artifacts_by_filename(path)`` before it is written.
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Optional, Sequence

from amberstudio.artifacts import (
    ArtifactMap,
    ArtifactRegistry,
    BinderLigandMdoutStates,
    BinderLigandReferenceRestart,
    BinderLigandRestartStates,
    BinderLigandTopology,
    BinderLigandTrajectoryNCStates,
    ComplexNucleicLigandMdoutStates,
    ComplexNucleicLigandReferenceRestart,
    ComplexNucleicLigandRestartStates,
    ComplexNucleicLigandTopology,
    ComplexNucleicLigandTrajectoryNCStates,
    ComplexProteinLigandMdoutStates,
    ComplexProteinLigandReferenceRestart,
    ComplexProteinLigandRestartStates,
    ComplexProteinLigandTopology,
    ComplexProteinLigandTrajectoryNCStates,
    Remlog,
)

from .fetch import ARCHIVE_SUFFIX, extract_single
from .index import BackupGroup, FlowName
from .keys import RunGroup, env_for_leg, md_node_id

__all__ = (
    "DECLARED_KINDS",
    "KIND_AUXILIARY",
    "KIND_MDOUT",
    "KIND_REFERENCE",
    "KIND_REMLOG",
    "KIND_RESTART",
    "KIND_TOPOLOGY",
    "KIND_TRAJECTORY",
    "KIND_UNKNOWN",
    "SEED_DIRNAME",
    "StagedRun",
    "StagedTrial",
    "TRIALS_DIRNAME",
    "TrialPayload",
    "UNDECLARED_NAMES",
    "UNDECLARED_SUFFIXES",
    "artifact_class_for",
    "assert_candidate_class",
    "classify_file",
    "collect_trial_payload",
    "lambda_label",
    "run_group_cwd",
    "stage_run_group",
    "trials_root_for",
    "write_artifact_map",
)

logger = logging.getLogger(__name__)

#: Sidecar directory holding the per-trial payload.  The leading ``__`` is
#: load-bearing: ``Pipeline.scan_system_dirs`` skips it.
TRIALS_DIRNAME = "__trials__"

#: Subdirectory of the system directory holding the declared starting artifacts.
SEED_DIRNAME = "__seed__"

KIND_TOPOLOGY = "topology"
KIND_TRAJECTORY = "trajectory"
KIND_RESTART = "restart"
KIND_REFERENCE = "reference"
KIND_REMLOG = "remlog"
KIND_MDOUT = "mdout"
KIND_AUXILIARY = "auxiliary"
KIND_UNKNOWN = "unknown"

#: The kinds ``artifactmap.yaml`` declares.  Anything else is staged but never
#: resolved by filename -- see the module docstring for why that matters (K5).
DECLARED_KINDS: tuple[str, ...] = (
    KIND_TOPOLOGY,
    KIND_TRAJECTORY,
    KIND_RESTART,
    KIND_REFERENCE,
    KIND_REMLOG,
)

#: Staged into ``__trials__`` and never declared in ``artifactmap.yaml``:
#: ``.mdin``, ``lambda.sch``, ``*.groupfile``, ``rest.in`` (all :data:`KIND_AUXILIARY`)
#: and every ``.mdout`` (:data:`KIND_MDOUT`, kept separate only because
#: ``ScopeRerunSource`` emits it as a ``BaseMdoutStates`` from the trial directory).
#: Declaring any of them would re-arm the filename-scan hazards described in the
#: module docstring -- ``.mdout`` in particular instantiates with ``check=True``.
UNDECLARED_SUFFIXES: tuple[str, ...] = (".mdin", ".sch", ".groupfile")
UNDECLARED_NAMES: tuple[str, ...] = ("lambda.sch", "rest.in")

#: ``(kind, env, target) -> artifact class``.  ``target`` discriminates protein from
#: nucleic complexes; it has no effect on the binder leg, where the ligand-only
#: classes are unambiguous.
_CLASS_TABLE: dict[tuple[str, str, str], type] = {
    (KIND_TOPOLOGY, "complex", "protein"): ComplexProteinLigandTopology,
    (KIND_TOPOLOGY, "complex", "nucleic"): ComplexNucleicLigandTopology,
    (KIND_TOPOLOGY, "binder", "protein"): BinderLigandTopology,
    (KIND_TOPOLOGY, "binder", "nucleic"): BinderLigandTopology,
    (KIND_TRAJECTORY, "complex", "protein"): ComplexProteinLigandTrajectoryNCStates,
    (KIND_TRAJECTORY, "complex", "nucleic"): ComplexNucleicLigandTrajectoryNCStates,
    (KIND_TRAJECTORY, "binder", "protein"): BinderLigandTrajectoryNCStates,
    (KIND_TRAJECTORY, "binder", "nucleic"): BinderLigandTrajectoryNCStates,
    (KIND_RESTART, "complex", "protein"): ComplexProteinLigandRestartStates,
    (KIND_RESTART, "complex", "nucleic"): ComplexNucleicLigandRestartStates,
    (KIND_RESTART, "binder", "protein"): BinderLigandRestartStates,
    (KIND_RESTART, "binder", "nucleic"): BinderLigandRestartStates,
    (KIND_REFERENCE, "complex", "protein"): ComplexProteinLigandReferenceRestart,
    (KIND_REFERENCE, "complex", "nucleic"): ComplexNucleicLigandReferenceRestart,
    (KIND_REFERENCE, "binder", "protein"): BinderLigandReferenceRestart,
    (KIND_REFERENCE, "binder", "nucleic"): BinderLigandReferenceRestart,
    # `.mdout` is deliberately absent from `DECLARED_KINDS` -- the filename scan
    # instantiates it with `check=True` -- but `ScopeRerunSource` still needs the
    # class to emit a `BaseMdoutStates` straight out of the trial directory.
    (KIND_MDOUT, "complex", "protein"): ComplexProteinLigandMdoutStates,
    (KIND_MDOUT, "complex", "nucleic"): ComplexNucleicLigandMdoutStates,
    (KIND_MDOUT, "binder", "protein"): BinderLigandMdoutStates,
    (KIND_MDOUT, "binder", "nucleic"): BinderLigandMdoutStates,
    (KIND_REMLOG, "complex", "protein"): Remlog,
    (KIND_REMLOG, "complex", "nucleic"): Remlog,
    (KIND_REMLOG, "binder", "protein"): Remlog,
    (KIND_REMLOG, "binder", "nucleic"): Remlog,
}

#: Trajectory suffixes ``S3Backup`` copies raw rather than wrapping in ``.tar.zst``.
_TRAJECTORY_SUFFIXES = (".nc", ".dcd")


def lambda_label(path: Path) -> Optional[str]:
    """Return the lambda label a state-file name ends with, or ``None``.

    ``complex_jmc28_0.00000.rst7`` is a member of a ``*RestartStates`` collection and
    yields ``"0.00000"``; ``complexref_jmc28.rst7`` is a single reference structure
    and yields ``None``.  The trailing token is the only thing distinguishing them,
    and getting it wrong puts the reference structure into the states glob.

    The label is returned as the **string** it appears as, not as a float:
    ``BaseStatesFile`` keys its ``states`` dict by that exact text and derives its
    ``decimals`` from it.

    Parameters
    ----------
    path : Path

    Returns
    -------
    str or None

    Examples
    --------
    >>> lambda_label(Path("complex_jmc28_0.00000.nc"))
    '0.00000'
    >>> lambda_label(Path("complexref_jmc28.rst7")) is None
    True
    """
    tail = path.stem.rsplit("_", 1)[-1]
    try:
        float(tail)
    except ValueError:
        return None
    return tail


def _is_lambda_keyed(path: Path) -> bool:
    """Return ``True`` when :func:`lambda_label` finds a lambda value on ``path``."""
    return lambda_label(path) is not None


def classify_file(path: Path) -> str:
    """Classify one staged backup file into a :data:`DECLARED_KINDS` kind or an aside.

    Parameters
    ----------
    path : Path
        A file inside a ``__trials__/t{n}_{leg}/`` directory.

    Returns
    -------
    str
        One of the ``KIND_*`` constants.

    Examples
    --------
    >>> classify_file(Path("complex_jmc28.parm7"))
    'topology'
    >>> classify_file(Path("complex_jmc28_0.00000.rst7"))
    'restart'
    >>> classify_file(Path("complexref_jmc28.rst7"))
    'reference'
    >>> classify_file(Path("complexref_jmc28_0.00000.rst7"))
    'reference'
    >>> classify_file(Path("remd_jmc28.log"))
    'remlog'
    >>> classify_file(Path("complex_jmc28_0.00000.mdout"))
    'mdout'
    >>> classify_file(Path("lambda.sch"))
    'auxiliary'
    """
    name = path.name
    suffix = path.suffix.lower()

    if suffix == ".parm7":
        return KIND_TOPOLOGY
    if suffix in _TRAJECTORY_SUFFIXES:
        return KIND_TRAJECTORY
    if suffix == ".rst7":
        # A production trial's own folder names its reference per window
        # (``complexref_x_0.00000.rst7``), so the ``ref`` stem decides before the λ key does.
        if name.split("_", 1)[0].endswith("ref"):
            return KIND_REFERENCE
        return KIND_RESTART if _is_lambda_keyed(path) else KIND_REFERENCE
    if suffix == ".log" and name.startswith(f"{Remlog.prefix}_"):
        return KIND_REMLOG
    if suffix == ".mdout":
        return KIND_MDOUT
    if name in UNDECLARED_NAMES or suffix in UNDECLARED_SUFFIXES:
        return KIND_AUXILIARY
    return KIND_UNKNOWN


@dataclass
class TrialPayload:
    """Every staged file of one ``(trial, leg)``, grouped by kind.

    Attributes
    ----------
    trial : int
    leg : str
        Kept verbatim, so ``binder_src`` stays distinguishable from ``binder_dst``.
    env : str
        ``"complex"`` or ``"binder"``; both CBFE binder legs collapse to ``binder``
        so environment gating actually applies to them.
    directory : Path
        ``<cwd>/__trials__/t{trial}_{leg}``.
    files : dict[str, list[Path]]
        Keyed by ``KIND_*``, each list sorted by name.
    """

    trial: int
    leg: str
    env: str
    directory: Path
    files: dict[str, list[Path]] = field(default_factory=dict)

    def of_kind(self, kind: str) -> list[Path]:
        """Return the sorted files of one kind (possibly empty)."""
        return self.files.get(kind, [])

    def one(self, kind: str) -> Optional[Path]:
        """Return the single file of one kind, or ``None`` when absent.

        Raises
        ------
        ValueError
            When more than one file of that kind is present, which for a topology
            or a reference restart means the trial directory merged two runs.
        """
        found = self.of_kind(kind)
        if not found:
            return None
        if len(found) > 1:
            raise ValueError(
                f"Expected at most one {kind} file in {self.directory}, found {len(found)}: {[p.name for p in found]}."
            )
        return found[0]

    @property
    def is_complete(self) -> bool:
        """``True`` when the payload has both a topology and a trajectory.

        These two are what ``SystemDirOK`` needs (K3) and what every downstream
        analysis node declares as required input.
        """
        return bool(self.of_kind(KIND_TOPOLOGY)) and bool(self.of_kind(KIND_TRAJECTORY))

    @property
    def trajectory_lambdas(self) -> tuple[str, ...]:
        """The lambda windows this trial actually has a trajectory for, sorted.

        A backup holds **only the endpoints** -- ``FilterStates(endpoints=True)`` is
        what fed the uploader -- so this is normally two values.  It is what
        ``states=`` has to be validated against before a pipeline is built: an
        explicit intermediate lambda would otherwise fail deep inside
        ``ScopeStateSlice.resolve_state_key`` at run time, after staging.
        """
        labels = {lambda_label(path) for path in self.of_kind(KIND_TRAJECTORY)}
        return tuple(sorted((label for label in labels if label is not None), key=float))


def collect_trial_payload(directory: Path, *, trial: int, leg: str, env: str) -> TrialPayload:
    """Classify every file in one staged trial directory.

    Any leftover ``*.tar.zst`` wrapper is unwrapped first, so this is safe to call
    on a directory that was populated by something other than
    :func:`~amberscope.rerun.fetch.run_download_plan`.

    Parameters
    ----------
    directory : Path
    trial : int
    leg : str
    env : str

    Returns
    -------
    TrialPayload
    """
    directory = Path(directory)
    for archive in sorted(directory.glob(f"*{ARCHIVE_SUFFIX}")):
        extracted = extract_single(archive)
        logger.debug("Unwrapped %s -> %s", archive.name, extracted.name)

    payload = TrialPayload(trial=trial, leg=leg, env=env, directory=directory)
    for path in sorted(directory.iterdir()):
        if not path.is_file():
            continue
        kind = classify_file(path)
        if kind == KIND_UNKNOWN:
            logger.info("Ignoring unrecognized backup file %s in %s.", path.name, directory)
            continue
        payload.files.setdefault(kind, []).append(path)
    return payload


def artifact_class_for(kind: str, env: str, target: str = "protein") -> type:
    """Look up the artifact class for a declared kind.

    Parameters
    ----------
    kind : str
        One of :data:`DECLARED_KINDS`.
    env : str
        ``"complex"`` or ``"binder"``.
    target : {"protein", "nucleic"}, default ``"protein"``
        Which complex family to use.  A backup carries no ``RunConfigFile``, so the
        target type is not recoverable from it -- the caller supplies it, and the
        default matches the overwhelmingly common case.

    Returns
    -------
    type

    Raises
    ------
    KeyError
        For an unknown ``(kind, env, target)`` combination.
    """
    return _CLASS_TABLE[(kind, env, target)]


def assert_candidate_class(artifact_cls: type, path: Path) -> None:
    """Verify that ``artifact_cls`` is one of the registry's candidates for ``path``.

    The guard rail on the class lookup.  Class selection here is driven by the
    parsed backup node id, not by the filename, so nothing else would notice if a
    lookup entry drifted away from the ``(prefix, suffix, tags)`` triple the
    registry actually resolves.

    Parameters
    ----------
    artifact_cls : type
    path : Path

    Raises
    ------
    ValueError
        When the registry would never produce this class for this filename.
    """
    candidates = ArtifactRegistry.candidate_artifacts_by_filename(path)
    if artifact_cls not in candidates:
        names = ", ".join(sorted(c.__name__ for c in candidates)) or "<none>"
        raise ValueError(
            f"Refusing to declare {path.name} as {artifact_cls.__name__}: the artifact registry "
            f"lists no such candidate for that filename. Candidates: {names}."
        )


def _map_entry(entry_id: str, artifact_cls: type, files: Sequence[Path], system_dir: Path) -> dict[str, Any]:
    """Build one ``artifactmap.yaml`` entry with paths relative to the system dir."""
    relative = [path.relative_to(system_dir).as_posix() for path in files]
    entry: dict[str, Any] = {"id": entry_id, "class": artifact_cls.__name__, "kwargs": {}}
    if len(relative) == 1:
        entry["file"] = relative[0]
    else:
        entry["files"] = relative
    return entry


def write_artifact_map(
    system_dir: Path,
    payload: TrialPayload,
    *,
    target: str = "protein",
) -> Path:
    """Write the system directory's ``artifactmap.yaml`` from a seeded payload.

    Only :data:`DECLARED_KINDS` are written.  Every chosen class is checked against
    :func:`assert_candidate_class` first.

    Parameters
    ----------
    system_dir : Path
        The system directory; the map is written at its top level and every path in
        it is relative to it.
    payload : TrialPayload
        A payload whose ``files`` already point *inside* ``system_dir`` -- i.e. the
        seed payload returned by :func:`_seed_system_dir`, not a ``__trials__`` one.
    target : {"protein", "nucleic"}, default ``"protein"``

    Returns
    -------
    Path
        The written ``artifactmap.yaml``.

    Raises
    ------
    ValueError
        From :func:`assert_candidate_class`, or when the seed carries no topology
        and no trajectory (``SystemDirOK`` would reject the directory anyway, and
        failing here names the reason).
    """
    system_dir = Path(system_dir)
    if not payload.is_complete:
        raise ValueError(
            f"Seed for system directory {system_dir} has no topology and/or no trajectory "
            f"(kinds present: {sorted(payload.files)}). `Pipeline.SystemDirOK` requires a "
            "structure or a trajectory artifact, so this directory would be rejected."
        )

    entries: list[dict[str, Any]] = []
    used_ids: set[str] = set()

    for kind in DECLARED_KINDS:
        files = payload.of_kind(kind)
        if not files:
            continue
        artifact_cls = artifact_class_for(kind, payload.env, target)
        for path in files:
            assert_candidate_class(artifact_cls, path)
        entry_id = f"{kind}_{payload.env}"
        if entry_id in used_ids:  # pragma: no cover - kinds are unique by construction
            entry_id = f"{entry_id}_{len(used_ids)}"
        used_ids.add(entry_id)
        entries.append(_map_entry(entry_id, artifact_cls, files, system_dir))

    map_path = Path(system_dir, f"{ArtifactMap.prefix}{ArtifactMap.suffix}")
    # `BaseArtifactFile.__init__` runs its path through `FileHandle`, which raises
    # `FileNotFoundError` for a path that does not exist yet -- so the destination has
    # to be touched before the map that will fill it can be constructed. Constructing
    # it (rather than dumping YAML directly) is what runs `ArtifactMap._validate` over
    # the entries, so a malformed entry fails here instead of at `Pipeline.launch`.
    map_path.touch()
    ArtifactMap(map_path, artifacts=entries).write()
    return map_path


def _link_relative(source: Path, destination: Path) -> None:
    """Symlink ``destination`` -> ``source`` with a target relative to the link.

    Relative targets are what let the whole staged tree be moved or archived without
    the seed going dangling.  The seed is a *view* on ``__trials__`` rather than a
    copy, because endpoint trajectories are the largest thing in a backup and
    nothing in the pipeline writes through this link.
    """
    if destination.is_symlink() or destination.exists():
        destination.unlink()
    destination.symlink_to(os.path.relpath(source, start=destination.parent))


def _seed_system_dir(system_dir: Path, payload: TrialPayload) -> TrialPayload:
    """Link one trial's declared files into ``<system_dir>/__seed__`` and re-classify.

    Parameters
    ----------
    system_dir : Path
    payload : TrialPayload
        The representative trial.

    Returns
    -------
    TrialPayload
        A payload whose paths live inside ``system_dir``, ready for
        :func:`write_artifact_map`.
    """
    seed_dir = Path(system_dir, SEED_DIRNAME)
    seed_dir.mkdir(parents=True, exist_ok=True)

    seeded = TrialPayload(trial=payload.trial, leg=payload.leg, env=payload.env, directory=seed_dir)
    for kind in DECLARED_KINDS:
        for source in payload.of_kind(kind):
            destination = seed_dir / source.name
            _link_relative(source, destination)
            seeded.files.setdefault(kind, []).append(destination)
    return seeded


@dataclass(frozen=True)
class StagedTrial:
    """One re-analyzable ``(trial, leg)`` and the MD node id it reproduces.

    Attributes
    ----------
    trial : int
    leg : str
    env : str
    directory : Path
        ``<cwd>/__trials__/t{trial}_{leg}``.
    node_id : str
        The production ``LambdaMDRun`` id the original run used -- **reconstructed**
        from ``(trial, leg, flow_name)``, not synthesized.  Every injected analysis
        work node id, and therefore every uploaded S3 key, is derived from it.
    payload : TrialPayload
    """

    trial: int
    leg: str
    env: str
    directory: Path
    node_id: str
    payload: TrialPayload


@dataclass
class StagedRun:
    """A backup run group materialized as a ``Pipeline`` working directory.

    Attributes
    ----------
    cwd : Path
        ``Pipeline.cwd``.
    sysname : str
        The ORIGINAL system name; also the name of the one system directory.
    group : RunGroup
        Parsed identity of the source backup, pinned onto the analysis upload.
    flow_name : FlowName
        The reconstructed flow name *and* how it was reconstructed.
    system_dir : Path
    seed_dir : Path
    artifact_map_path : Path
    trials : list of StagedTrial
        Sorted by ``(trial, leg)``.
    skipped : list of tuple[int, str]
        ``(trial, leg)`` pairs dropped for missing topology/trajectory.
    """

    cwd: Path
    sysname: str
    group: RunGroup
    flow_name: FlowName
    system_dir: Path
    seed_dir: Path
    artifact_map_path: Path
    trials: list[StagedTrial] = field(default_factory=list)
    skipped: list[tuple[int, str]] = field(default_factory=list)

    @property
    def trials_root(self) -> Path:
        """``<cwd>/__trials__``."""
        return Path(self.cwd, TRIALS_DIRNAME)

    @property
    def only_systems(self) -> set[str]:
        """Pass to ``Pipeline.launch(only_systems=...)``.

        Defensive: a stray directory under ``cwd`` cannot then become a second
        system, which would also trip ``scan_system_dirs``' Vertex/Edge mixing guard.
        """
        return {self.sysname}


def run_group_cwd(stage_root: Path, group: RunGroup, subdir: Optional[str] = None) -> Path:
    """Return the ``Pipeline.cwd`` one staged run group (or partition) occupies.

    Parameters
    ----------
    stage_root : Path
        Where run groups are materialized.
    group : RunGroup
    subdir : str, optional
        A per-partition subdirectory.  ``None`` -- the default, and the only value
        a single-pipeline run ever uses -- reproduces the original layout exactly.

    Returns
    -------
    Path
        ``<stage_root>/<sysname>-<hash>-<date>[/<subdir>]``.

    Examples
    --------
    >>> group = RunGroup(sysname="jmc28", unique_hash="a1b2c3d4", date_str="2026-06-30")
    >>> run_group_cwd(Path("/stage"), group).as_posix()
    '/stage/jmc28-a1b2c3d4-2026-06-30'
    >>> run_group_cwd(Path("/stage"), group, "binder_src").as_posix()
    '/stage/jmc28-a1b2c3d4-2026-06-30/binder_src'
    """
    cwd = Path(stage_root, group.name)
    return cwd if not subdir else Path(cwd, subdir)


def trials_root_for(stage_root: Path, group: RunGroup, subdir: Optional[str] = None) -> Path:
    """Return the ``__trials__`` root a download plan should target.

    Parameters
    ----------
    stage_root : Path
        Where run groups are materialized.
    group : RunGroup
    subdir : str, optional
        See :func:`run_group_cwd`.  A run split into ligand-coherent leg partitions
        gives each one its own tree, because ``scope_trial_collect`` /
        ``scope_trial_report`` are fixed node ids that would otherwise collide on
        disk as well as in S3.

    Returns
    -------
    Path
        ``<stage_root>/<sysname>-<hash>-<date>[/<subdir>]/__trials__``.
    """
    return Path(run_group_cwd(stage_root, group, subdir), TRIALS_DIRNAME)


def stage_run_group(
    backup_group: BackupGroup,
    *,
    stage_root: Path,
    flow_name: FlowName,
    subdir: Optional[str] = None,
    trials: Optional[Iterable[tuple[int, str]]] = None,
    target: str = "protein",
    strict_trials: bool = True,
) -> StagedRun:
    """Build the pipeline tree for one already-downloaded run group.

    Assumes :func:`~amberscope.rerun.fetch.run_download_plan` has populated
    ``<stage_root>/<group>[/<subdir>]/__trials__/t{n}_{leg}/``.

    Parameters
    ----------
    backup_group : BackupGroup
        The indexed run group; used for its identity and its ``(trial, leg)`` set.
    stage_root : Path
    flow_name : FlowName
        Resolved by :meth:`~amberscope.rerun.index.BackupGroup.resolve_flow_name`.
    subdir : str, optional
        See :func:`run_group_cwd`.  Must match what
        :func:`trials_root_for` was given for the same partition, since this is
        where the already-downloaded payload is looked for.  Each partition gets
        its own system directory, ``__seed__`` and ``artifactmap.yaml``, and its
        seed links only into its *own* ``__trials__``.
    trials : Iterable[tuple[int, str]], optional
        Restrict to these ``(trial, leg)`` pairs.  Defaults to every pair the group
        holds.  A partitioned run passes its own legs' pairs here.
    target : {"protein", "nucleic"}, default ``"protein"``
    strict_trials : bool, default True
        Raise when a staged trial directory lacks a topology or a trajectory.  With
        ``False`` the trial is logged and skipped, and recorded in
        :attr:`StagedRun.skipped`.

    Returns
    -------
    StagedRun

    Raises
    ------
    FileNotFoundError
        When no staged trial directory exists at all.
    ValueError
        On an incomplete trial with ``strict_trials=True``, or from
        :func:`write_artifact_map`.
    """
    group = backup_group.group
    cwd = run_group_cwd(stage_root, group, subdir)
    trials_root = Path(cwd, TRIALS_DIRNAME)
    wanted = sorted(set(trials)) if trials is not None else backup_group.trials

    payloads: list[TrialPayload] = []
    skipped: list[tuple[int, str]] = []
    for trial, leg in wanted:
        directory = Path(trials_root, f"t{trial}_{leg}")
        if not directory.is_dir():
            if strict_trials:
                raise FileNotFoundError(
                    f"Staged trial directory {directory} does not exist. Run the download plan "
                    f"for run group '{group.name}' before staging it."
                )
            logger.warning("Skipping trial t%d_%s: %s does not exist.", trial, leg, directory)
            skipped.append((trial, leg))
            continue

        payload = collect_trial_payload(directory, trial=trial, leg=leg, env=env_for_leg(leg))
        if not payload.is_complete:
            message = (
                f"Staged trial t{trial}_{leg} at {directory} is missing a "
                f"{'topology' if not payload.of_kind(KIND_TOPOLOGY) else 'trajectory'}; "
                f"kinds present: {sorted(payload.files)}."
            )
            if strict_trials:
                raise ValueError(message)
            logger.warning("%s Skipping it.", message)
            skipped.append((trial, leg))
            continue
        payloads.append(payload)

    if not payloads:
        raise FileNotFoundError(
            f"No usable staged trials for run group '{group.name}' under {trials_root}. "
            f"Requested: {wanted or '<none>'}."
        )

    system_dir = Path(cwd, group.sysname)
    system_dir.mkdir(parents=True, exist_ok=True)
    seeded = _seed_system_dir(system_dir, payloads[0])
    map_path = write_artifact_map(system_dir, seeded, target=target)

    staged = StagedRun(
        cwd=cwd,
        sysname=group.sysname,
        group=group,
        flow_name=flow_name,
        system_dir=system_dir,
        seed_dir=Path(system_dir, SEED_DIRNAME),
        artifact_map_path=map_path,
        skipped=skipped,
    )
    for payload in payloads:
        staged.trials.append(
            StagedTrial(
                trial=payload.trial,
                leg=payload.leg,
                env=payload.env,
                directory=payload.directory,
                node_id=md_node_id(payload.trial, payload.leg, flow_name.name),
                payload=payload,
            )
        )
    return staged
