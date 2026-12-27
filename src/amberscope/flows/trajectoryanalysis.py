"""Trajectory-analysis flows plus the tar/S3 batch runners that drive them.

Migrated whole-file out of ``ideayacustom.customflows.trajectoryanalysis``: the
module imported nothing from ``ideayacustom`` and every analysis node it wires
now lives in ``amberscope``, so keeping it here removes ``ideayacustom``'s
dependency on ``amberscope`` entirely.  Class names are unchanged.

``S3Mover``/``S3URL`` are imported under ``try/except ImportError`` (the ``aws``
extra) and ``watpocket`` availability is probed with :func:`find_spec`, so the
module imports cleanly without either optional dependency.

.. deprecated::
   The three runner classes here -- :class:`S3TarZekeAnalysisRunner`,
   :class:`TarApoProteinRMSDRunner` and :class:`S3TarApoProteinRMSDRunner` -- read a
   backup format that **no longer exists**.  amberstudio commit ``b3f1506``
   ("S3Backup: don't tar files", 2026-06-30) replaced one tar per run with a
   directory tree, so ``_list_archive_urls``' ``.tar.zst`` scan now matches the
   *single-file wrappers* inside that tree.  Those wrappers are flat
   (``arcname=file_path.name``), ``_discover_trial_members`` requires
   ``len(parts) >= 2``, zero trials are found, and ``run()`` returns ``[]`` -- with
   no error at all.

   They keep working on backups written **before 2026-06-30**.  For anything newer
   use ``scopererun`` / :class:`~amberscope.rerun.runner.S3BackupAnalysisRunner`,
   which also handles remlogs, all six producer flows' node-id conventions, and
   publishes its results back to S3.

   Every silent failure path in these classes has been made loud rather than fixed:
   the modern layout raises :class:`LegacyBackupLayoutError`, an empty listing raises
   ``FileNotFoundError``, an archive yielding no trials raises, and ``_log`` no longer
   swallows messages when no logger was passed.
"""

from __future__ import annotations

import logging
import re
import shutil
import subprocess
import tarfile
import warnings
from contextlib import contextmanager
from copy import deepcopy
from importlib.util import find_spec
from pathlib import Path, PurePosixPath
from typing import Any, Iterable, Iterator, Literal, Optional, Sequence

import zstandard as zstd
import MDAnalysis as mda

from amberstudio import Pipeline
from amberstudio.artifacts import (
    ArtifactMap,
    ComplexProteinLigandTopology,
    ComplexProteinLigandTrajectoryNC,
    ProteinTargetTrajectoryNC,
    TargetProteinRestart,
    TargetProteinReferenceRestart,
    TargetProteinTopology,
)
from amberstudio.flows import BaseFlow
from amberstudio.primitives import ResourceRequest
from amberstudio.schedulers import ReferenceScheduler
from amberstudio.worknodes import (
    BindingSiteRMSD,
    BindingSiteRMSF,
    LigandRMSD,
    ProteinLigandHBondAnalysis,
    ProteinRMSD,
)

from amberscope.worknodes import (
    AnalysisHTMLReport,
    ContactBarcodePlot,
    ContactFrequencySummary,
    LigandRotatableBondDihedrals,
    ProteinLigandContacts,
    ProteinLigandSaltBridgeAnalysis,
    ProteinLigandWaterBridgeAnalysis,
    Watpocket,
)
from amberscope.rerun.keys import looks_like_backup_tree
from amberscope.rerun.runner import close_pipeline_loggers
from amberscope.worknodes.s3analysis import build_s3_analysis_node

try:
    from amberstudio.execution import S3Mover, S3URL
except ImportError:  # pragma: no cover - optional dependency
    S3Mover = None
    S3URL = None

__all__ = (
    "TrajectoryAnalysisFlow",
    "ApoProteinRMSDFlow",
    "LegacyBackupLayoutError",
    "S3TarZekeAnalysisRunner",
    "TarApoProteinRMSDRunner",
    "S3TarApoProteinRMSDRunner",
)

logger = logging.getLogger(__name__)

_HAS_WATPOCKET = find_spec("watpocket") is not None

#: The amberstudio commit and date that made these runners obsolete.
_CUTOFF_COMMIT = "b3f1506"
_CUTOFF_DATE = "2026-06-30"

_DEPRECATION_MSG = (
    "{name} reads the pre-{cutoff_date} S3 backup format (one tar per run). amberstudio "
    "{commit} ('S3Backup: don't tar files', {cutoff_date}) replaced it with a directory tree, "
    "on which this class finds zero trials and returns an empty list. Use scopererun / "
    "amberscope.rerun.runner.S3BackupAnalysisRunner for backups written on or after {cutoff_date}."
).format(name="{name}", cutoff_date=_CUTOFF_DATE, commit=_CUTOFF_COMMIT)


class LegacyBackupLayoutError(RuntimeError):
    """The archive or prefix does not have the pre-``b3f1506`` layout these runners read.

    Raised instead of the historical behaviour, which was to find nothing and return
    ``[]``.  Two triggers:

    * the S3 prefix has the **modern** directory-tree fingerprint
      (:func:`~amberscope.rerun.keys.looks_like_backup_tree`), or
    * an archive opened fine but yielded no trial members at all, which is what a
      modern single-file ``.tar.zst`` wrapper looks like from in here.
    """


def _warn_deprecated(cls: type) -> None:
    """Emit the shared ``DeprecationWarning`` for a legacy runner's constructor."""
    warnings.warn(
        _DEPRECATION_MSG.format(name=cls.__name__),
        DeprecationWarning,
        stacklevel=3,
    )


def _check_backup_fingerprint(keys: Sequence[str], prefix: str, *, url: str, assume_legacy_layout: bool) -> None:
    """Refuse a modern backup tree loudly instead of finding nothing in it.

    Parameters
    ----------
    keys : Sequence[str]
        Every object key under ``prefix``, not just the archive-suffixed ones -- the
        fingerprint is structural and a modern tree's ``.nc`` files are part of it.
    prefix : str
        The listing prefix.
    url : str
        For the error message.
    assume_legacy_layout : bool
        Escape hatch: skip the check entirely.

    Raises
    ------
    LegacyBackupLayoutError
    """
    if assume_legacy_layout:
        return
    if not looks_like_backup_tree(keys, prefix):
        return
    raise LegacyBackupLayoutError(
        f"{url} has the post-{_CUTOFF_COMMIT} backup layout: keys are nested as "
        f"'<sysname>-<hash>-<date>/<node_id>-<sysname>-<hash>-<date>/...'.\n"
        f"These runners read the pre-{_CUTOFF_DATE} format (one tar per run) and would find "
        "zero trials here and return an empty list.\n"
        "Use `scopererun` (or amberscope.rerun.runner.S3BackupAnalysisRunner), which reads this "
        "layout, handles remlogs and all six producer flows, and publishes results back to S3.\n"
        "Pass assume_legacy_layout=True to bypass this check."
    )


def _require_trial_members(
    trial_members: dict[int, dict[str, list[str]]],
    member_names: Iterable[str],
    *,
    label: str,
) -> None:
    """Refuse an archive that yielded no trials.

    The historical behaviour was to iterate an empty mapping and return ``[]``, which
    is precisely what a modern single-file ``.tar.zst`` wrapper produces: it is flat,
    so ``len(member_path.parts) >= 2`` never holds.

    Parameters
    ----------
    trial_members : dict
        As returned by ``_discover_trial_members``.
    member_names : Iterable[str]
        The archive's member names, for the message.
    label : str
        Identifies the archive.

    Raises
    ------
    LegacyBackupLayoutError
    """
    if trial_members:
        return
    names = list(member_names)
    listed = "\n".join(f"  - {name}" for name in names[:10])
    more = f"\n  ... and {len(names) - 10} more" if len(names) > 10 else ""
    raise LegacyBackupLayoutError(
        f"Archive '{label}' contains no recognizable trial members. Its first members are:\n"
        f"{listed or '  <empty archive>'}{more}\n\n"
        f"A pre-{_CUTOFF_DATE} backup nests members as '<node_id>/<file>'. A flat archive is what "
        f"amberstudio {_CUTOFF_COMMIT} writes as a single-file wrapper inside the modern directory "
        "tree -- use `scopererun` for those."
    )


class TrajectoryAnalysisFlow(BaseFlow):
    """Trajectory-analysis flow with RMSD, contacts, hydration, and HTML reporting.

    Pass ``s3_analysis_url`` to append a single
    :class:`~amberscope.worknodes.s3analysis.ScopeS3AnalysisBackup` funnel as a
    **side branch** (never on the ``leaf`` path) that uploads every analysis output
    and no trajectory.  ``None`` -- the default -- creates no node at all.

    Raises
    ------
    ImportError
        If ``s3_analysis_url`` is given but boto3 / ``S3Backup`` is unavailable.
    """

    def __init__(
        self,
        name: str = "trajanalysis",
        *,
        ligand_selection: str = "resname LIG",
        protein_selection: str = "protein",
        hbond_hydrogens_selection: str | None = None,
        hbond_acceptors_selection: str | None = None,
        block_average: bool = False,
        block_n_blocks: int | None = None,
        block_size: int | None = None,
        block_confidence_level: float = 0.95,
        protein_rmsd_mask: str = "protein and backbone",
        binding_site_rmsd_selection: str = "(byres (protein and around 5 (resname LIG))) and not name H*",
        binding_site_mask: str = "(byres (protein and around 5 (resname LIG))) and not name H*",
        pocket_selection: str = "protein and around 5 resname LIG",
        water_selection: str = "resname WAT HOH H2O TIP3 TIP4 TIP5 SOL",
        contacts_step: int = 1,
        contacts_cores: int = 4,
        contacts_parallel_strategy: Literal["chunk", "queue"] = "queue",
        contacts_min_occupancy: float = 0.10,
        barcode_top_n: int = 20,
        pocket_distance_cutoff: float = 3.5,
        pocket_protein_distance_cutoff: float = 4.0,
        pocket_protein_neighbor_cutoff: float = 4.5,
        pocket_minimum_protein_neighbors: int = 6,
        torsion_bin_width_deg: float = 20.0,
        s3_analysis_url: Optional[str] = None,
        s3_mover: Optional[Any] = None,
        logger: str | bool = "file",
    ) -> None:
        super().__init__(name)
        if contacts_step < 1:
            raise ValueError(f"contacts_step must be >= 1. Got: {contacts_step}")

        ligand_rmsd = LigandRMSD(
            f"ligand_rmsd_{self.name}",
            ligand_selection=f"({ligand_selection}) and not name H*",
            fit_selection=None,
            reference_frame=0,
            block_average=block_average,
            n_blocks=block_n_blocks,
            block_size=block_size,
            confidence_level=block_confidence_level,
            logger=logger,
        )

        ligand_rotatable_bond_dihedrals = LigandRotatableBondDihedrals(
            f"dihedrals_{self.name}",
            ligand_selection=ligand_selection,
            start=None,
            stop=None,
            step=1,
            logger=logger,
        )

        protein_rmsd = ProteinRMSD(
            f"protein_rmsd_{self.name}",
            mask=protein_rmsd_mask,
            fit_selection=protein_rmsd_mask,
            reference_frame=0,
            block_average=block_average,
            n_blocks=block_n_blocks,
            block_size=block_size,
            confidence_level=block_confidence_level,
            logger=logger,
        )

        binding_site_rmsd = BindingSiteRMSD(
            f"binding_site_rmsd_{self.name}",
            selection=binding_site_rmsd_selection,
            fit_selection=protein_rmsd_mask,
            reference_frame=0,
            block_average=block_average,
            n_blocks=block_n_blocks,
            block_size=block_size,
            confidence_level=block_confidence_level,
            logger=logger,
        )

        protein_ligand_contacts = ProteinLigandContacts(
            f"prolif_{self.name}",
            ligand_selection=ligand_selection,
            protein_selection=protein_selection,
            interactions=None,
            start=None,
            stop=None,
            step=contacts_step,
            compute=ResourceRequest(cores=contacts_cores),
            parallel_strategy=contacts_parallel_strategy,
            write_lignetwork_html=True,
            lignetwork_kind="aggregate",
            lignetwork_threshold=0.30,
            logger=logger,
        )

        protein_ligand_hbonds = ProteinLigandHBondAnalysis(
            f"hbonds_{self.name}",
            protein_selection=protein_selection,
            ligand_selection=ligand_selection,
            hydrogens_selection=hbond_hydrogens_selection,
            acceptors_selection=hbond_acceptors_selection,
            start=None,
            stop=None,
            step=1,
            d_a_cutoff=3.5,
            d_h_a_angle_cutoff=150.0,
            block_average=block_average,
            n_blocks=block_n_blocks,
            block_size=block_size,
            confidence_level=block_confidence_level,
            logger=logger,
        )

        protein_ligand_salt_bridges = ProteinLigandSaltBridgeAnalysis(
            f"salt_bridges_{self.name}",
            ligand_positive_selection=f"{ligand_selection} and name N*",
            ligand_negative_selection=f"{ligand_selection} and (name O* or name S*)",
            start=None,
            stop=None,
            step=contacts_step,
            logger=logger,
        )

        protein_ligand_water_bridges = ProteinLigandWaterBridgeAnalysis(
            f"water_bridges_{self.name}",
            ligand_selection=ligand_selection,
            protein_selection=protein_selection,
            water_selection=water_selection,
            ligand_distance_cutoff=3.5,
            protein_distance_cutoff=3.5,
            start=None,
            stop=None,
            step=contacts_step,
            logger=logger,
        )

        contact_frequency_summary = ContactFrequencySummary(
            f"contact_frequency_summary_{self.name}",
            min_occupancy=contacts_min_occupancy,
            top_n=None,
            block_average=block_average,
            n_blocks=block_n_blocks,
            block_size=block_size,
            confidence_level=block_confidence_level,
            logger=logger,
        )

        contact_barcode_plot = ContactBarcodePlot(
            f"contact_barcode_plot_{self.name}",
            top_n=barcode_top_n,
            min_occupancy=contacts_min_occupancy,
            logger=logger,
        )

        binding_site_rmsf = BindingSiteRMSF(
            f"rmsf_{self.name}",
            mask=binding_site_mask,
            fit_selection=protein_rmsd_mask,
            by_residue=True,
            block_average=block_average,
            n_blocks=block_n_blocks,
            block_size=block_size,
            confidence_level=block_confidence_level,
            logger=logger,
        )

        watpocket_analysis = None
        if _HAS_WATPOCKET:
            watpocket_analysis = Watpocket(
                f"watpocket_{self.name}",
                selection=pocket_selection,
                draw="pdb",
                logger=logger,
            )

        analysis_report = AnalysisHTMLReport(
            f"analysis_report_{self.name}",
            torsion_bin_width_deg=torsion_bin_width_deg,
            logger=logger,
        )

        self.dag.add_edge(self.root, ligand_rmsd)
        self.dag.add_edge(self.root, ligand_rotatable_bond_dihedrals)
        self.dag.add_edge(self.root, protein_rmsd)
        self.dag.add_edge(self.root, binding_site_rmsd)
        self.dag.add_edge(self.root, protein_ligand_contacts)
        self.dag.add_edge(self.root, protein_ligand_hbonds)
        self.dag.add_edge(self.root, protein_ligand_salt_bridges)
        self.dag.add_edge(self.root, protein_ligand_water_bridges)
        self.dag.add_edge(self.root, binding_site_rmsf)
        if watpocket_analysis is not None:
            self.dag.add_edge(self.root, watpocket_analysis)

        self.dag.add_edge(protein_ligand_contacts, contact_frequency_summary)
        self.dag.add_edge(protein_ligand_contacts, contact_barcode_plot)

        self.dag.add_edge(ligand_rmsd, analysis_report)
        self.dag.add_edge(ligand_rotatable_bond_dihedrals, analysis_report)
        self.dag.add_edge(protein_rmsd, analysis_report)
        self.dag.add_edge(binding_site_rmsd, analysis_report)
        self.dag.add_edge(protein_ligand_contacts, analysis_report)
        self.dag.add_edge(protein_ligand_hbonds, analysis_report)
        self.dag.add_edge(protein_ligand_salt_bridges, analysis_report)
        self.dag.add_edge(protein_ligand_water_bridges, analysis_report)
        self.dag.add_edge(contact_frequency_summary, analysis_report)
        self.dag.add_edge(contact_barcode_plot, analysis_report)
        self.dag.add_edge(binding_site_rmsf, analysis_report)
        if watpocket_analysis is not None:
            self.dag.add_edge(watpocket_analysis, analysis_report)

        self.dag.add_edge(analysis_report, self.leaf)

        # Side branch: the uploader hangs off the analysis nodes, never off ``leaf``.
        self.s3_analysis_node = build_s3_analysis_node(
            s3_analysis_url,
            wnid=f"s3analysis_{self.name}",
            flow_name=self.name,
            s3_mover=s3_mover,
        )
        if self.s3_analysis_node is not None:
            s3_sources = [
                ligand_rmsd,
                ligand_rotatable_bond_dihedrals,
                protein_rmsd,
                binding_site_rmsd,
                protein_ligand_contacts,
                protein_ligand_hbonds,
                protein_ligand_salt_bridges,
                protein_ligand_water_bridges,
                contact_frequency_summary,
                contact_barcode_plot,
                binding_site_rmsf,
                analysis_report,
            ]
            if watpocket_analysis is not None:
                s3_sources.append(watpocket_analysis)
            for source_node in s3_sources:
                self.dag.add_edge(source_node, self.s3_analysis_node)


class ApoProteinRMSDFlow(BaseFlow):
    """Minimal apo-analysis flow with protein and binding-site RMSD outputs."""

    def __init__(
        self,
        name: str = "apo_protein_rmsd",
        *,
        protein_rmsd_mask: str = "protein and backbone",
        binding_site_rmsd_selection: str,
        fit_selection: str | None = None,
        block_average: bool = False,
        block_n_blocks: int | None = None,
        block_size: int | None = None,
        block_confidence_level: float = 0.95,
        logger: str | bool = "file",
    ) -> None:
        super().__init__(name)

        rmsd_fit_selection = protein_rmsd_mask if fit_selection is None else fit_selection

        protein_rmsd = ProteinRMSD(
            f"protein_rmsd_{self.name}",
            mask=protein_rmsd_mask,
            fit_selection=rmsd_fit_selection,
            reference_frame=0,
            block_average=block_average,
            n_blocks=block_n_blocks,
            block_size=block_size,
            confidence_level=block_confidence_level,
            logger=logger,
        )

        binding_site_rmsd = BindingSiteRMSD(
            f"binding_site_rmsd_{self.name}",
            selection=binding_site_rmsd_selection,
            fit_selection=rmsd_fit_selection,
            reference_frame=0,
            block_average=block_average,
            n_blocks=block_n_blocks,
            block_size=block_size,
            confidence_level=block_confidence_level,
            logger=logger,
        )

        self.dag.add_edge(self.root, protein_rmsd)
        self.dag.add_edge(self.root, binding_site_rmsd)
        self.dag.add_edge(protein_rmsd, self.leaf)
        self.dag.add_edge(binding_site_rmsd, self.leaf)


class S3TarZekeAnalysisRunner:
    """Stream S3 backup archives one at a time and run ``TrajectoryAnalysisFlow`` per complex trial.

    .. deprecated::
       Reads the pre-``b3f1506`` (2026-06-30) backup format. Use ``scopererun`` /
       :class:`~amberscope.rerun.runner.S3BackupAnalysisRunner` for anything newer;
       see this module's docstring.

    Parameters
    ----------
    assume_legacy_layout : bool, default False
        Skip the modern-layout fingerprint check in :meth:`_list_archive_urls`. Only
        useful when a genuinely legacy tree happens to trip the structural test.
    strict_trials : bool, default True
        Raise when a discovered trial has no usable topology or trajectory member,
        instead of logging a warning and skipping it. **Behaviour change**: a
        partially complete pre-cutoff archive that used to yield its good trials now
        aborts. Pass ``False`` to restore the old warn-and-skip.
    """

    trial_topology_prefix = "filterout_complex_trajs_backup_t"
    trial_trajectory_prefix = "endpoint_complexfilter_t"
    archive_suffixes = (".tar", ".tar.zst")

    def __init__(
        self,
        *,
        s3_url: str,
        output_root: Path,
        endpoint_selector: str = "lowest",
        analysis_max_cores: int = 1,
        analysis_flow_kwargs: Optional[dict[str, Any]] = None,
        ignore_checkpoint: bool = True,
        validate_checkpoint: bool = False,
        overwrite_existing: bool = False,
        assume_legacy_layout: bool = False,
        strict_trials: bool = True,
        s3_mover: Optional[Any] = None,
        logger: Any = None,
    ) -> None:
        _warn_deprecated(type(self))
        if S3Mover is None or S3URL is None:
            raise ImportError("boto3 is not installed. Cannot use S3TarZekeAnalysisRunner.")
        self.assume_legacy_layout = assume_legacy_layout
        self.strict_trials = strict_trials
        self.s3_url = s3_url
        self.output_root = Path(output_root)
        self.endpoint_selector = endpoint_selector
        self.analysis_max_cores = analysis_max_cores
        self.analysis_flow_kwargs = dict(analysis_flow_kwargs or {})
        self.ignore_checkpoint = ignore_checkpoint
        self.validate_checkpoint = validate_checkpoint
        self.overwrite_existing = overwrite_existing
        self.logger = logger
        self._s3_url = S3URL.parse(s3_url)
        self._s3_mover = s3_mover
        self._trial_regex = re.compile(r"_(?:t|trial_?)(\d+)_", flags=re.IGNORECASE)

    def run(self) -> list[Path]:
        """Run the whole sweep: for every S3 archive, stage, analyse and report.

        Returns
        -------
        list[pathlib.Path]
            One report path per archive processed, in listing order.

        Raises
        ------
        LegacyBackupLayoutError
            When the prefix uses the post-2026-06-30 ``S3Backup`` layout.  This runner
            reads the *legacy* layout only; use the ``scopererun`` console script (see
            :mod:`amberscope.rerun.runner`) for anything written after that date.
        """
        self.output_root.mkdir(parents=True, exist_ok=True)
        report_paths: list[Path] = []
        archive_urls = self._list_archive_urls()
        for archive_url in archive_urls:
            archive_reports = self._run_archive(archive_url)
            report_paths.extend(archive_reports)
        return report_paths

    def _run_archive(self, archive_url: str) -> list[Path]:
        archive_label = self._archive_label_from_url(archive_url)
        archive_root = self.output_root / archive_label
        if archive_root.exists() and not self.overwrite_existing:
            self._log(
                "info",
                f"Skipping archive {archive_url} because output directory already exists: {archive_root}",
            )
            return self._collect_existing_reports(archive_root)
        archive_root.mkdir(parents=True, exist_ok=True)

        staging_root = archive_root / "__staging__"
        if staging_root.exists():
            shutil.rmtree(staging_root)
        staging_root.mkdir(parents=True, exist_ok=True)
        local_archive = staging_root / PurePosixPath(S3URL.parse(archive_url).key).name
        report_paths: list[Path] = []

        try:
            self._log("info", f"Downloading archive {archive_url} -> {local_archive}")
            self._get_s3_mover().download(archive_url, str(local_archive), logger=self.logger, mode="copy")
            with self._open_archive(local_archive) as archive:
                trial_members = self._discover_trial_members(archive)
                _require_trial_members(trial_members, archive.getnames(), label=archive_label)
                for trial_number in sorted(trial_members):
                    report_path = self._run_trial_from_archive(
                        archive=archive,
                        archive_label=archive_label,
                        archive_root=archive_root,
                        trial_number=trial_number,
                        member_table=trial_members[trial_number],
                    )
                    if report_path is not None:
                        report_paths.append(report_path)
        finally:
            if local_archive.exists():
                local_archive.unlink()
            if staging_root.exists():
                shutil.rmtree(staging_root)
            trial_stage_root = archive_root / "__trial_stage__"
            if trial_stage_root.exists():
                shutil.rmtree(trial_stage_root)

        return report_paths

    @staticmethod
    def _collect_existing_reports(archive_root: Path) -> list[Path]:
        """Return previously generated trial reports under ``archive_root``."""

        return sorted(archive_root.glob("trial_*/**/analysis-report_t*.html"))

    def _run_trial_from_archive(
        self,
        *,
        archive: tarfile.TarFile,
        archive_label: str,
        archive_root: Path,
        trial_number: int,
        member_table: dict[str, list[str]],
    ) -> Optional[Path]:
        topology_member = self._select_topology_member(member_table.get("topology", []))
        trajectory_member = self._select_trajectory_member(member_table.get("trajectory", []))
        if topology_member is None or trajectory_member is None:
            message = f"Trial {trial_number} in {archive_label} is missing topology or trajectory members."
            if self.strict_trials:
                raise LegacyBackupLayoutError(
                    f"{message} Pass strict_trials=False to skip it and continue with the rest."
                )
            self._log("warning", f"Skipping trial {trial_number} in {archive_label}: {message}")
            return None

        trial_label = f"trial_{trial_number}"
        final_trial_dir = archive_root / trial_label
        if final_trial_dir.exists():
            if not self.overwrite_existing:
                raise FileExistsError(
                    f"Refusing to overwrite existing trial output directory: {final_trial_dir}. "
                    "Set overwrite_existing=True to replace it."
                )
            shutil.rmtree(final_trial_dir)

        trial_stage_root = archive_root / "__trial_stage__" / trial_label
        if trial_stage_root.exists():
            shutil.rmtree(trial_stage_root)
        trial_stage_root.mkdir(parents=True, exist_ok=True)

        try:
            system_dir = trial_stage_root / f"t{trial_number}"
            inputs_dir = system_dir / "__inputs__"
            inputs_dir.mkdir(parents=True, exist_ok=True)

            topology_path = self._materialize_topology_member(archive, topology_member, inputs_dir)
            trajectory_path = self._materialize_archive_member(archive, trajectory_member, inputs_dir)
            self._write_artifact_map(system_dir, topology_path, trajectory_path)
            flow_name = self._get_trial_flow_name(trial_number)
            self._run_nested_pipeline(
                run_root=trial_stage_root,
                trial_label=trial_label,
                trial_number=trial_number,
                flow_name=flow_name,
            )
            artifact_map = system_dir / f"{ArtifactMap.prefix}{ArtifactMap.suffix}"
            if artifact_map.exists():
                artifact_map.unlink()
            if inputs_dir.exists():
                shutil.rmtree(inputs_dir)
            shutil.move(str(system_dir), str(final_trial_dir))
            report_name = f"analysis-report_t{trial_number}.html"
            report_path = self._get_leaf_report_path(final_trial_dir, flow_name, report_name)
            return report_path
        finally:
            if trial_stage_root.exists():
                shutil.rmtree(trial_stage_root)

    def _run_nested_pipeline(self, *, run_root: Path, trial_label: str, trial_number: int, flow_name: str) -> None:
        pipeline = Pipeline(
            f"trajanalysis_s3_analysis_t{trial_number}",
            cwd=run_root,
            scheduler=ReferenceScheduler(
                max_cores=self.analysis_max_cores,
                max_gpus=0,
                allow_gpu_oversubscription=True,
            ),
            ignore_checkpoint=self.ignore_checkpoint,
            validate_checkpoint=self.validate_checkpoint,
        )
        flow_kwargs = deepcopy(self.analysis_flow_kwargs)
        flow_kwargs.setdefault("name", flow_name)
        pipeline.append_flow(TrajectoryAnalysisFlow(**flow_kwargs))
        try:
            pipeline.launch()
        finally:
            self._close_pipeline_loggers(pipeline)

    def _get_trial_flow_name(self, trial_number: int) -> str:
        """Return the flow name that will be used for a staged trial pipeline."""

        return str(self.analysis_flow_kwargs.get("name", f"trajanalysis_t{trial_number}"))

    @staticmethod
    def _get_leaf_report_path(trial_dir: Path, flow_name: str, report_name: str) -> Path:
        """Return the report copied into the flow leaf work directory."""

        report_path = trial_dir / f"leaf_{flow_name}" / report_name
        if not report_path.is_file():
            raise FileNotFoundError(f"Expected analysis report was not created in leaf output: {report_path}")
        return report_path

    @staticmethod
    def _close_pipeline_loggers(pipeline: Any) -> None:
        """Close file-backed log handlers created by a nested trial pipeline.

        Thin delegation to :func:`amberscope.rerun.runner.close_pipeline_loggers`,
        which holds the implementation now that the rerun runner needs it too. The
        method is kept -- and kept a ``@staticmethod`` taking the pipeline -- because
        it is the documented seam and is called directly by
        ``tests/flows/test_trajectoryanalysis_s3.py``.
        """
        close_pipeline_loggers(pipeline)

    @staticmethod
    def _close_logger(log: Any, seen_logger_ids: set[int]) -> None:
        """Flush, close, and detach handlers from ``log`` once.

        Delegates to :func:`amberscope.rerun.runner.close_logger`.
        """
        from amberscope.rerun.runner import close_logger

        close_logger(log, seen_logger_ids)

    def _write_artifact_map(self, system_dir: Path, topology_path: Path, trajectory_path: Path) -> None:
        system_dir.mkdir(parents=True, exist_ok=True)
        artifact_map_path = system_dir / f"{ArtifactMap.prefix}{ArtifactMap.suffix}"
        artifact_map_path.touch()
        artifact_map = ArtifactMap(
            artifact_map_path,
            version=1,
            artifacts=[
                {
                    "id": "complex_topology",
                    "class": ComplexProteinLigandTopology.__name__,
                    "file": topology_path.relative_to(system_dir).as_posix(),
                    "kwargs": {},
                },
                {
                    "id": "complex_trajectory",
                    "class": ComplexProteinLigandTrajectoryNC.__name__,
                    "file": trajectory_path.relative_to(system_dir).as_posix(),
                    "kwargs": {},
                },
            ],
        )
        artifact_map.write()

    def _discover_trial_members(self, archive: tarfile.TarFile) -> dict[int, dict[str, list[str]]]:
        trial_members: dict[int, dict[str, list[str]]] = {}
        for member in archive.getmembers():
            if not member.isfile():
                continue
            member_path = PurePosixPath(member.name)
            if len(member_path.parts) < 2:
                continue
            node_id = member_path.parts[0]
            if node_id.startswith(self.trial_topology_prefix):
                trial_number = self._extract_trial_number(node_id)
                trial_members.setdefault(trial_number, {"topology": [], "trajectory": []})["topology"].append(
                    member.name
                )
            elif node_id.startswith(self.trial_trajectory_prefix):
                trial_number = self._extract_trial_number(node_id)
                trial_members.setdefault(trial_number, {"topology": [], "trajectory": []})["trajectory"].append(
                    member.name
                )
        return trial_members

    def _select_topology_member(self, candidates: list[str]) -> Optional[str]:
        prioritized = sorted(
            candidates,
            key=lambda name: (
                0 if name.endswith(".parm7.tar.zst") else 1 if name.endswith(".parm7") else 2,
                name,
            ),
        )
        for candidate in prioritized:
            if candidate.endswith(".parm7.tar.zst") or candidate.endswith(".parm7"):
                return candidate
        return None

    def _select_trajectory_member(self, candidates: list[str]) -> Optional[str]:
        nc_candidates = sorted([candidate for candidate in candidates if candidate.endswith(".nc")])
        if len(nc_candidates) == 0:
            return None
        if len(nc_candidates) == 1:
            return nc_candidates[0]

        keyed: list[tuple[float, str]] = []
        for candidate in nc_candidates:
            state_lambda = self._parse_state_lambda(candidate)
            if state_lambda is not None:
                keyed.append((state_lambda, candidate))
        if len(keyed) == 0:
            return nc_candidates[0]

        selector = self.endpoint_selector.lower()
        if selector == "lowest":
            return min(keyed)[1]
        if selector == "highest":
            return max(keyed)[1]
        try:
            wanted = float(self.endpoint_selector)
        except ValueError as exc:
            raise ValueError(
                f"Unsupported endpoint_selector={self.endpoint_selector!r}. "
                "Use 'lowest', 'highest', or a numeric lambda string."
            ) from exc
        for state_lambda, candidate in keyed:
            if abs(state_lambda - wanted) < 1e-8:
                return candidate
        raise ValueError(
            f"Requested endpoint selector {self.endpoint_selector!r} not present in candidates: {nc_candidates}"
        )

    def _materialize_topology_member(self, archive: tarfile.TarFile, member_name: str, inputs_dir: Path) -> Path:
        extracted_path = self._materialize_archive_member(archive, member_name, inputs_dir)
        if extracted_path.suffixes[-2:] == [".tar", ".zst"]:
            parm7_root = inputs_dir / "__decoded_topology__"
            parm7_root.mkdir(parents=True, exist_ok=True)
            self._extract_tar_zstd(extracted_path, parm7_root)
            parm7_candidates = sorted(parm7_root.rglob("*.parm7"))
            if len(parm7_candidates) == 0:
                raise FileNotFoundError(f"No .parm7 file found after decoding {extracted_path}")
            return parm7_candidates[0]
        if extracted_path.suffix == ".parm7":
            return extracted_path
        raise FileNotFoundError(f"Unsupported topology payload extracted from archive: {extracted_path}")

    def _materialize_archive_member(self, archive: tarfile.TarFile, member_name: str, inputs_dir: Path) -> Path:
        try:
            archive.extract(member_name, path=inputs_dir, filter="data")
        except TypeError:  # pragma: no cover - Python < 3.12 compatibility
            archive.extract(member_name, path=inputs_dir)
        return inputs_dir / member_name

    def _extract_tar_zstd(self, source_path: Path, dest_dir: Path) -> None:
        dctx = zstd.ZstdDecompressor()
        with open(source_path, "rb") as f_in:
            with dctx.stream_reader(f_in) as reader:
                with tarfile.open(fileobj=reader, mode="r:") as inner_tar:
                    try:
                        inner_tar.extractall(path=dest_dir, filter="data")
                    except TypeError:  # pragma: no cover - Python < 3.12 compatibility
                        inner_tar.extractall(path=dest_dir)

    def _list_archive_urls(self) -> list[str]:
        """List the legacy archives under the prefix, refusing a modern tree.

        Every key is collected, not just the archive-suffixed ones: the modern-layout
        fingerprint is structural, and its ``.nc`` files are part of the structure.
        This is also where the historical silent failure lived -- a modern tree's
        single-file ``.tar.zst`` wrappers all end in ``.tar.zst``, so they were happily
        listed, opened, and found to contain no trials.

        Raises
        ------
        FileNotFoundError
            When the prefix holds no objects at all.
        LegacyBackupLayoutError
            When the prefix has the post-``b3f1506`` directory-tree shape.
        """
        mover = self._get_s3_mover()
        paginator = mover.s3_client.get_paginator("list_objects_v2")
        all_keys: list[str] = []
        archive_urls: list[str] = []
        for page in paginator.paginate(Bucket=self._s3_url.bucket, Prefix=self._s3_url.key):
            for obj in page.get("Contents", []):
                key = obj["Key"]
                if key.endswith("/"):
                    continue
                all_keys.append(key)
                if any(key.endswith(suffix) for suffix in self.archive_suffixes):
                    archive_urls.append(f"s3://{self._s3_url.bucket}/{key}")

        if not all_keys:
            raise FileNotFoundError(f"No objects found at {self.s3_url}.")
        _check_backup_fingerprint(
            all_keys,
            self._s3_url.key,
            url=self.s3_url,
            assume_legacy_layout=self.assume_legacy_layout,
        )
        return sorted(archive_urls)

    def _get_s3_mover(self) -> Any:
        if self._s3_mover is None:
            self._s3_mover = S3Mover(self.s3_url)
        return self._s3_mover

    @staticmethod
    def _archive_label_from_url(archive_url: str) -> str:
        key_name = PurePosixPath(S3URL.parse(archive_url).key).name
        if key_name.endswith(".tar.zst"):
            return key_name[: -len(".tar.zst")]
        if key_name.endswith(".tar"):
            return key_name[: -len(".tar")]
        return Path(key_name).stem

    def _extract_trial_number(self, node_id: str) -> int:
        match = self._trial_regex.search(f"_{node_id}_")
        if match is None:
            raise ValueError(f"Could not extract a trial number from node id: {node_id}")
        return int(match.group(1))

    @staticmethod
    def _parse_state_lambda(member_name: str) -> Optional[float]:
        stem = Path(member_name).stem
        maybe_lambda = stem.split("_")[-1]
        try:
            return float(maybe_lambda)
        except ValueError:
            return None

    @contextmanager
    def _open_archive(self, archive_path: Path) -> Iterator[tarfile.TarFile]:
        if archive_path.suffixes[-2:] == [".tar", ".zst"]:
            dctx = zstd.ZstdDecompressor()
            with open(archive_path, "rb") as f_in:
                with dctx.stream_reader(f_in) as reader:
                    with tarfile.open(fileobj=reader, mode="r:") as archive:
                        yield archive
            return
        with tarfile.open(archive_path, mode="r") as archive:
            yield archive

    def _log(self, level: str, message: str) -> None:
        """Log through the caller's logger, or this module's when none was given.

        ``self.logger`` defaults to ``None``, and the original implementation returned
        immediately in that case -- which is why the "found no trials" and "skipping
        trial" warnings on a modern backup were invisible even to someone watching the
        run. The module logger is the fallback so nothing is ever swallowed again.
        """
        target = self.logger if self.logger is not None else logger
        log_method = getattr(target, level, None)
        if callable(log_method):
            log_method(message)


class TarApoProteinRMSDRunner:
    """Run apo protein/binding-site RMSD analysis for local tar archives.

    .. deprecated::
       Reads the pre-``b3f1506`` (2026-06-30) backup format. Use ``scopererun`` /
       :class:`~amberscope.rerun.runner.S3BackupAnalysisRunner` for anything newer;
       see this module's docstring.

    Parameters
    ----------
    strict_trials : bool, default True
        Raise when a discovered trial has no usable topology or trajectory member,
        instead of logging a warning and skipping it. **Behaviour change**: a
        partially complete pre-cutoff archive that used to yield its good trials now
        aborts. Pass ``False`` to restore the old warn-and-skip.
    """

    trial_topology_prefix = "filterout_complex_trajs_backup_t"
    trial_trajectory_prefix = "endpoint_complexfilter_t"
    archive_suffixes = (".tar", ".tar.zst")

    def __init__(
        self,
        *,
        archive_paths: list[Path] | tuple[Path, ...],
        output_root: Path,
        binding_site_rmsd_selection: str,
        protein_rmsd_mask: str = "protein and backbone",
        fit_selection: str | None = None,
        state_selector: str = "1.0000",
        analysis_max_cores: int = 1,
        analysis_flow_kwargs: Optional[dict[str, Any]] = None,
        reference_path: Optional[Path] = None,
        reference_topology_path: Optional[Path] = None,
        ignore_checkpoint: bool = True,
        validate_checkpoint: bool = False,
        overwrite_existing: bool = False,
        trial_topology_prefix: Optional[str] = None,
        trial_trajectory_prefix: Optional[str] = None,
        strict_trials: bool = True,
        logger: Any = None,
    ) -> None:
        if type(self) is TarApoProteinRMSDRunner:
            # The S3 subclass emits its own warning; without this guard it would emit two.
            _warn_deprecated(type(self))
        self.strict_trials = strict_trials
        self.archive_paths = [Path(path) for path in archive_paths]
        self.output_root = Path(output_root)
        self.analysis_max_cores = analysis_max_cores
        self.ignore_checkpoint = ignore_checkpoint
        self.validate_checkpoint = validate_checkpoint
        self.overwrite_existing = overwrite_existing
        self.logger = logger
        self.reference_path = Path(reference_path).expanduser().resolve() if reference_path is not None else None
        self.reference_topology_path = (
            Path(reference_topology_path).expanduser().resolve() if reference_topology_path is not None else None
        )
        self.state_selector = state_selector
        if trial_topology_prefix is not None:
            self.trial_topology_prefix = trial_topology_prefix
        if trial_trajectory_prefix is not None:
            self.trial_trajectory_prefix = trial_trajectory_prefix

        self.analysis_flow_kwargs = dict(analysis_flow_kwargs or {})
        self.analysis_flow_kwargs.setdefault("binding_site_rmsd_selection", binding_site_rmsd_selection)
        self.analysis_flow_kwargs.setdefault("protein_rmsd_mask", protein_rmsd_mask)
        if fit_selection is not None:
            self.analysis_flow_kwargs.setdefault("fit_selection", fit_selection)

        self._trial_regex = re.compile(r"_(?:t|trial_?)(\d+)_", flags=re.IGNORECASE)

    def run(self) -> list[Path]:
        """Run the whole sweep: for every local tar archive, stage and analyse it.

        Returns
        -------
        list[pathlib.Path]
            One pipeline ``leaf`` directory per archive, in sorted archive order.
        """
        self.output_root.mkdir(parents=True, exist_ok=True)
        leaf_dirs: list[Path] = []
        for archive_path in sorted(self.archive_paths):
            leaf_dirs.extend(self._run_archive(archive_path))
        return leaf_dirs

    def _run_archive(self, archive_path: Path) -> list[Path]:
        archive_label = self._archive_label_from_path(archive_path)
        archive_root = self.output_root / archive_label
        if archive_root.exists() and not self.overwrite_existing:
            self._log(
                "info",
                f"Skipping archive {archive_path} because output directory already exists: {archive_root}",
            )
            return self._collect_existing_leaf_dirs(archive_root)
        archive_root.mkdir(parents=True, exist_ok=True)

        staging_root = archive_root / "__staging__"
        if staging_root.exists():
            shutil.rmtree(staging_root)
        staging_root.mkdir(parents=True, exist_ok=True)
        local_archive = staging_root / archive_path.name
        leaf_dirs: list[Path] = []
        archive_succeeded = False

        try:
            self._log("info", f"Staging local archive {archive_path} -> {local_archive}")
            shutil.copy2(archive_path, local_archive)
            with self._open_archive(local_archive) as archive:
                trial_members = self._discover_trial_members(archive)
                _require_trial_members(trial_members, archive.getnames(), label=archive_label)
                self._log(
                    "info",
                    f"Discovered {len(trial_members)} trial(s) in archive {archive_label}: {sorted(trial_members)}",
                )
                for trial_number in sorted(trial_members):
                    leaf_dir = self._run_trial_from_archive(
                        archive=archive,
                        archive_label=archive_label,
                        archive_root=archive_root,
                        trial_number=trial_number,
                        member_table=trial_members[trial_number],
                    )
                    if leaf_dir is not None:
                        leaf_dirs.append(leaf_dir)
            archive_succeeded = True
        finally:
            trial_stage_root = archive_root / "__trial_stage__"
            if archive_succeeded:
                if local_archive.exists():
                    local_archive.unlink()
                if staging_root.exists():
                    shutil.rmtree(staging_root)
                if trial_stage_root.exists():
                    shutil.rmtree(trial_stage_root)
            else:
                self._log(
                    "warning",
                    f"Preserving failed archive staging for debugging under {archive_root}",
                )

        return leaf_dirs

    @staticmethod
    def _collect_existing_leaf_dirs(archive_root: Path) -> list[Path]:
        return sorted(
            [
                path
                for path in archive_root.glob("trial_*/leaf_*")
                if (path / "protein-rmsd.dat").is_file() and (path / "binding-site-rmsd.dat").is_file()
            ]
        )

    def _run_trial_from_archive(
        self,
        *,
        archive: tarfile.TarFile,
        archive_label: str,
        archive_root: Path,
        trial_number: int,
        member_table: dict[str, list[str]],
    ) -> Optional[Path]:
        topology_member = self._select_topology_member(member_table.get("topology", []))
        trajectory_member = self._select_trajectory_member(member_table.get("trajectory", []))
        self._log(
            "info",
            f"Archive {archive_label} trial {trial_number}: selected topology member={topology_member!r}, "
            f"trajectory member={trajectory_member!r}",
        )
        if topology_member is None or trajectory_member is None:
            message = f"Trial {trial_number} in {archive_label} is missing target topology or trajectory members."
            if self.strict_trials:
                raise LegacyBackupLayoutError(
                    f"{message} Pass strict_trials=False to skip it and continue with the rest."
                )
            self._log("warning", f"Skipping trial {trial_number} in {archive_label}: {message}")
            return None

        trial_label = f"trial_{trial_number}"
        final_trial_dir = archive_root / trial_label
        if final_trial_dir.exists():
            if not self.overwrite_existing:
                raise FileExistsError(
                    f"Refusing to overwrite existing trial output directory: {final_trial_dir}. "
                    "Set overwrite_existing=True to replace it."
                )
            shutil.rmtree(final_trial_dir)

        trial_stage_root = archive_root / "__trial_stage__" / trial_label
        if trial_stage_root.exists():
            shutil.rmtree(trial_stage_root)
        trial_stage_root.mkdir(parents=True, exist_ok=True)
        trial_succeeded = False

        try:
            system_dir = trial_stage_root / f"t{trial_number}"
            inputs_dir = system_dir / "__inputs__"
            inputs_dir.mkdir(parents=True, exist_ok=True)

            topology_path = self._materialize_topology_member(archive, topology_member, inputs_dir)
            trajectory_path = self._materialize_archive_member(archive, trajectory_member, inputs_dir)
            self._log(
                "info",
                f"Archive {archive_label} trial {trial_number}: materialized topology={topology_path}, "
                f"trajectory={trajectory_path}",
            )
            protein_resids = self._get_protein_resids(topology_path)
            protein_residue_mask = self._resids_to_cpptraj_mask(protein_resids)
            protein_topology_path, protein_trajectory_path = self._extract_protein_only_inputs(
                topology_path=topology_path,
                trajectory_path=trajectory_path,
                inputs_dir=inputs_dir,
                protein_residue_mask=protein_residue_mask,
            )
            reference_path = self._stage_reference_file(
                inputs_dir=inputs_dir,
                complex_topology_path=topology_path,
                protein_topology_path=protein_topology_path,
                protein_residue_mask=protein_residue_mask,
            )
            startup_structure_path = self._stage_startup_structure(
                inputs_dir=inputs_dir,
                protein_topology_path=protein_topology_path,
                protein_trajectory_path=protein_trajectory_path,
                reference_path=reference_path,
            )
            self._log(
                "info",
                f"Archive {archive_label} trial {trial_number}: staged protein topology={protein_topology_path}, "
                f"protein trajectory={protein_trajectory_path}, startup structure={startup_structure_path}, "
                f"reference={reference_path}",
            )
            self._write_artifact_map(
                system_dir,
                topology_path=protein_topology_path,
                trajectory_path=protein_trajectory_path,
                startup_structure_path=startup_structure_path,
                reference_path=reference_path,
            )
            flow_name = self._get_trial_flow_name(trial_number)
            self._run_nested_pipeline(
                run_root=trial_stage_root,
                trial_number=trial_number,
                flow_name=flow_name,
            )
            artifact_map = system_dir / f"{ArtifactMap.prefix}{ArtifactMap.suffix}"
            if artifact_map.exists():
                artifact_map.unlink()
            if inputs_dir.exists():
                shutil.rmtree(inputs_dir)
            shutil.move(str(system_dir), str(final_trial_dir))
            trial_succeeded = True
            return self._get_leaf_output_dir(final_trial_dir, flow_name)
        finally:
            if trial_succeeded and trial_stage_root.exists():
                shutil.rmtree(trial_stage_root)
            elif not trial_succeeded:
                self._log(
                    "warning",
                    f"Preserving failed trial staging for debugging under {trial_stage_root}",
                )

    def _run_nested_pipeline(self, *, run_root: Path, trial_number: int, flow_name: str) -> None:
        pipeline = Pipeline(
            f"apo_tar_analysis_t{trial_number}",
            cwd=run_root,
            scheduler=ReferenceScheduler(
                max_cores=self.analysis_max_cores,
                max_gpus=0,
                allow_gpu_oversubscription=True,
            ),
            ignore_checkpoint=self.ignore_checkpoint,
            validate_checkpoint=self.validate_checkpoint,
        )
        flow_kwargs = deepcopy(self.analysis_flow_kwargs)
        flow_kwargs.setdefault("name", flow_name)
        pipeline.append_flow(ApoProteinRMSDFlow(**flow_kwargs))
        try:
            pipeline.launch()
        finally:
            S3TarZekeAnalysisRunner._close_pipeline_loggers(pipeline)

    def _get_trial_flow_name(self, trial_number: int) -> str:
        return str(self.analysis_flow_kwargs.get("name", f"apo_protein_rmsd_t{trial_number}"))

    @staticmethod
    def _get_leaf_output_dir(trial_dir: Path, flow_name: str) -> Path:
        leaf_dir = trial_dir / f"leaf_{flow_name}"
        if not leaf_dir.is_dir():
            raise FileNotFoundError(f"Expected leaf output directory was not created: {leaf_dir}")
        for output_name in ("protein-rmsd.dat", "binding-site-rmsd.dat"):
            output_path = leaf_dir / output_name
            if not output_path.is_file():
                raise FileNotFoundError(f"Expected apo RMSD output was not created: {output_path}")
        return leaf_dir

    def _write_artifact_map(
        self,
        system_dir: Path,
        *,
        topology_path: Path,
        trajectory_path: Path,
        startup_structure_path: Path,
        reference_path: Optional[Path],
    ) -> None:
        system_dir.mkdir(parents=True, exist_ok=True)
        artifact_map_path = system_dir / f"{ArtifactMap.prefix}{ArtifactMap.suffix}"
        artifact_map_path.touch()
        artifacts = [
            {
                "id": "target_topology",
                "class": TargetProteinTopology.__name__,
                "file": topology_path.relative_to(system_dir).as_posix(),
                "kwargs": {},
            },
            {
                "id": "target_trajectory",
                "class": ProteinTargetTrajectoryNC.__name__,
                "file": trajectory_path.relative_to(system_dir).as_posix(),
                "kwargs": {},
            },
            {
                "id": "target_structure",
                "class": TargetProteinRestart.__name__,
                "file": startup_structure_path.relative_to(system_dir).as_posix(),
                "kwargs": {},
            },
        ]
        if reference_path is not None:
            artifacts.append(
                {
                    "id": "target_reference",
                    "class": TargetProteinReferenceRestart.__name__,
                    "file": reference_path.relative_to(system_dir).as_posix(),
                    "kwargs": {},
                }
            )
        artifact_map = ArtifactMap(artifact_map_path, version=1, artifacts=artifacts)
        artifact_map.write()
        self._log("info", f"Wrote apo artifact map for staged trial at {artifact_map_path}")

    def _extract_protein_only_inputs(
        self,
        *,
        topology_path: Path,
        trajectory_path: Path,
        inputs_dir: Path,
        protein_residue_mask: str,
    ) -> tuple[Path, Path]:
        protein_topology = inputs_dir / f"target_{topology_path.stem}.parm7"
        protein_trajectory = inputs_dir / f"target_{trajectory_path.stem}.nc"
        topology_cpp_script = inputs_dir / "extract_protein_only_topology.cpptraj.in"
        topology_cpp_script.write_text(
            "\n".join(
                [
                    f"parm {topology_path}",
                    f"parmstrip !({protein_residue_mask})",
                    f"parmwrite out {protein_topology}",
                    "run",
                    "quit",
                    "",
                ]
            ),
            encoding="utf-8",
        )
        trajectory_cpp_script = inputs_dir / "extract_protein_only_trajectory.cpptraj.in"
        trajectory_cpp_script.write_text(
            "\n".join(
                [
                    f"parm {topology_path}",
                    f"trajin {trajectory_path}",
                    f"strip !({protein_residue_mask})",
                    f"trajout {protein_trajectory} netcdf",
                    "run",
                    "quit",
                    "",
                ]
            ),
            encoding="utf-8",
        )
        self._log(
            "info",
            f"Extracting protein-only inputs with cpptraj using residue mask '{protein_residue_mask}' "
            f"for topology={topology_path} trajectory={trajectory_path}",
        )
        topology_completed = subprocess.run(
            ["cpptraj", str(topology_cpp_script), "-o", "extract_protein_only_topology.cpptraj.log"],
            cwd=inputs_dir,
            capture_output=True,
            text=True,
            check=False,
        )
        if topology_completed.returncode != 0:
            err_msg = (
                f"cpptraj failed while extracting protein-only topology from {topology_path.name}. "
                f"stdout:\n{topology_completed.stdout}\nstderr:\n{topology_completed.stderr}"
            )
            raise RuntimeError(err_msg)
        trajectory_completed = subprocess.run(
            ["cpptraj", str(trajectory_cpp_script), "-o", "extract_protein_only_trajectory.cpptraj.log"],
            cwd=inputs_dir,
            capture_output=True,
            text=True,
            check=False,
        )
        if trajectory_completed.returncode != 0:
            err_msg = (
                f"cpptraj failed while extracting protein-only trajectory from {trajectory_path.name}. "
                f"stdout:\n{trajectory_completed.stdout}\nstderr:\n{trajectory_completed.stderr}"
            )
            raise RuntimeError(err_msg)
        if not protein_topology.is_file() or not protein_trajectory.is_file():
            raise FileNotFoundError(
                "cpptraj did not produce the expected protein-only topology/trajectory outputs: "
                f"{protein_topology}, {protein_trajectory}"
            )
        self._log(
            "info",
            f"cpptraj protein-only extraction complete: topology={protein_topology}, trajectory={protein_trajectory}",
        )
        return protein_topology, protein_trajectory

    @staticmethod
    def _get_protein_resids(topology_path: Path) -> list[int]:
        universe = mda.Universe(topology_path)
        protein_atoms = universe.select_atoms("protein")
        if len(protein_atoms) == 0:
            raise ValueError(f"No protein atoms found while preparing apo RMSD inputs from {topology_path}")
        return [int(resid) for resid in protein_atoms.residues.resids]

    @staticmethod
    def _resids_to_cpptraj_mask(resids: list[int]) -> str:
        if len(resids) == 0:
            raise ValueError("Cannot build a cpptraj residue mask from an empty residue list.")
        sorted_resids = sorted(set(int(resid) for resid in resids))
        ranges: list[str] = []
        start = sorted_resids[0]
        prev = sorted_resids[0]
        for resid in sorted_resids[1:]:
            if resid == prev + 1:
                prev = resid
                continue
            ranges.append(f":{start}" if start == prev else f":{start}-{prev}")
            start = prev = resid
        ranges.append(f":{start}" if start == prev else f":{start}-{prev}")
        return ",".join(ranges)

    def _stage_reference_file(
        self,
        *,
        inputs_dir: Path,
        complex_topology_path: Path,
        protein_topology_path: Path,
        protein_residue_mask: str,
    ) -> Optional[Path]:
        if self.reference_path is None:
            return None
        if not self.reference_path.is_file():
            raise FileNotFoundError(f"Shared apo RMSD reference does not exist: {self.reference_path}")
        if self.reference_topology_path is not None and not self.reference_topology_path.is_file():
            raise FileNotFoundError(
                f"Shared apo RMSD reference topology does not exist: {self.reference_topology_path}"
            )
        staged_reference = inputs_dir / self.reference_path.name
        if self._reference_matches_topology(protein_topology_path, self.reference_path):
            shutil.copy2(self.reference_path, staged_reference)
            self._log("info", f"Staged protein-only reference directly from {self.reference_path}")
            return staged_reference

        full_reference_copy = inputs_dir / f"full_{self.reference_path.name}"
        shutil.copy2(self.reference_path, full_reference_copy)
        reference_topology_for_stripping = (
            self.reference_topology_path if self.reference_topology_path is not None else complex_topology_path
        )
        cpp_script = inputs_dir / "extract_protein_reference.cpptraj.in"
        cpp_script.write_text(
            "\n".join(
                [
                    f"parm {reference_topology_for_stripping}",
                    f"trajin {full_reference_copy} 1 1 1",
                    f"strip !({protein_residue_mask})",
                    f"trajout {staged_reference} restart",
                    "run",
                    "quit",
                    "",
                ]
            ),
            encoding="utf-8",
        )
        completed = subprocess.run(
            ["cpptraj", str(cpp_script), "-o", "extract_protein_reference.cpptraj.log"],
            cwd=inputs_dir,
            capture_output=True,
            text=True,
            check=False,
        )
        if completed.returncode != 0:
            err_msg = (
                f"cpptraj failed while extracting a protein-only reference from {self.reference_path.name}. "
                f"stdout:\n{completed.stdout}\nstderr:\n{completed.stderr}"
            )
            raise RuntimeError(err_msg)
        if not staged_reference.is_file():
            raise FileNotFoundError(f"cpptraj did not produce the expected protein-only reference: {staged_reference}")
        self._log(
            "info",
            f"Derived protein-only reference at {staged_reference} from {self.reference_path} "
            f"using reference topology {reference_topology_for_stripping}",
        )
        return staged_reference

    @staticmethod
    def _reference_matches_topology(topology_path: Path, reference_path: Path) -> bool:
        try:
            if reference_path.suffix.lower() == ".rst7":
                mda.Universe(topology_path, reference_path, format="INPCRD")
            else:
                mda.Universe(topology_path, reference_path)
        except Exception:
            return False
        return True

    def _stage_startup_structure(
        self,
        *,
        inputs_dir: Path,
        protein_topology_path: Path,
        protein_trajectory_path: Path,
        reference_path: Optional[Path],
    ) -> Path:
        if reference_path is not None:
            startup_structure = inputs_dir / f"target_{protein_topology_path.stem}.rst7"
            shutil.copy2(reference_path, startup_structure)
            return startup_structure

        startup_structure = inputs_dir / f"target_{protein_trajectory_path.stem}.rst7"
        cpp_script = inputs_dir / "extract_protein_startup_structure.cpptraj.in"
        cpp_script.write_text(
            "\n".join(
                [
                    f"parm {protein_topology_path}",
                    f"trajin {protein_trajectory_path} 1 1 1",
                    f"trajout {startup_structure} restart",
                    "run",
                    "quit",
                    "",
                ]
            ),
            encoding="utf-8",
        )
        completed = subprocess.run(
            ["cpptraj", str(cpp_script), "-o", "extract_protein_startup_structure.cpptraj.log"],
            cwd=inputs_dir,
            capture_output=True,
            text=True,
            check=False,
        )
        if completed.returncode != 0:
            err_msg = (
                f"cpptraj failed while extracting startup structure from {protein_trajectory_path.name}. "
                f"stdout:\n{completed.stdout}\nstderr:\n{completed.stderr}"
            )
            raise RuntimeError(err_msg)
        if not startup_structure.is_file():
            raise FileNotFoundError(f"cpptraj did not produce the expected startup structure: {startup_structure}")
        return startup_structure

    def _discover_trial_members(self, archive: tarfile.TarFile) -> dict[int, dict[str, list[str]]]:
        trial_members: dict[int, dict[str, list[str]]] = {}
        for member in archive.getmembers():
            if not member.isfile():
                continue
            member_path = PurePosixPath(member.name)
            if len(member_path.parts) < 2:
                continue
            node_id = member_path.parts[0]
            if node_id.startswith(self.trial_topology_prefix):
                trial_number = self._extract_trial_number(node_id)
                trial_members.setdefault(trial_number, {"topology": [], "trajectory": []})["topology"].append(
                    member.name
                )
            elif node_id.startswith(self.trial_trajectory_prefix):
                trial_number = self._extract_trial_number(node_id)
                trial_members.setdefault(trial_number, {"topology": [], "trajectory": []})["trajectory"].append(
                    member.name
                )
        return trial_members

    def _select_topology_member(self, candidates: list[str]) -> Optional[str]:
        prioritized = sorted(
            candidates,
            key=lambda name: (
                0 if name.endswith(".parm7.tar.zst") else 1 if name.endswith(".parm7") else 2,
                name,
            ),
        )
        for candidate in prioritized:
            if candidate.endswith(".parm7.tar.zst") or candidate.endswith(".parm7"):
                return candidate
        return None

    def _select_trajectory_member(self, candidates: list[str]) -> Optional[str]:
        nc_candidates = sorted([candidate for candidate in candidates if candidate.endswith(".nc")])
        if len(nc_candidates) == 0:
            return None
        if len(nc_candidates) == 1:
            return nc_candidates[0]

        keyed: list[tuple[float, str]] = []
        for candidate in nc_candidates:
            state_lambda = self._parse_state_lambda(candidate)
            if state_lambda is not None:
                keyed.append((state_lambda, candidate))
        if len(keyed) == 0:
            return nc_candidates[0]

        selector = self.state_selector.lower()
        if selector == "lowest":
            return min(keyed)[1]
        if selector == "highest":
            return max(keyed)[1]
        try:
            wanted = float(self.state_selector)
        except ValueError as exc:
            raise ValueError(
                f"Unsupported state_selector={self.state_selector!r}. "
                "Use 'lowest', 'highest', or a numeric lambda string."
            ) from exc
        for state_lambda, candidate in keyed:
            if abs(state_lambda - wanted) < 1e-8:
                return candidate
        raise ValueError(f"Requested state selector {self.state_selector!r} not present in candidates: {nc_candidates}")

    def _materialize_topology_member(self, archive: tarfile.TarFile, member_name: str, inputs_dir: Path) -> Path:
        extracted_path = self._materialize_archive_member(archive, member_name, inputs_dir)
        if extracted_path.suffixes[-2:] == [".tar", ".zst"]:
            parm7_root = inputs_dir / "__decoded_topology__"
            parm7_root.mkdir(parents=True, exist_ok=True)
            self._extract_tar_zstd(extracted_path, parm7_root)
            parm7_candidates = sorted(parm7_root.rglob("*.parm7"))
            if len(parm7_candidates) == 0:
                raise FileNotFoundError(f"No .parm7 file found after decoding {extracted_path}")
            self._log(
                "info",
                f"Decoded topology archive {extracted_path}; parm7 candidates: "
                f"{[candidate.as_posix() for candidate in parm7_candidates]}",
            )
            return parm7_candidates[0]
        if extracted_path.suffix == ".parm7":
            self._log("info", f"Using direct topology payload {extracted_path}")
            return extracted_path
        raise FileNotFoundError(f"Unsupported topology payload extracted from archive: {extracted_path}")

    def _materialize_archive_member(self, archive: tarfile.TarFile, member_name: str, inputs_dir: Path) -> Path:
        try:
            archive.extract(member_name, path=inputs_dir, filter="data")
        except TypeError:  # pragma: no cover - Python < 3.12 compatibility
            archive.extract(member_name, path=inputs_dir)
        return inputs_dir / member_name

    def _extract_tar_zstd(self, source_path: Path, dest_dir: Path) -> None:
        dctx = zstd.ZstdDecompressor()
        with open(source_path, "rb") as f_in:
            with dctx.stream_reader(f_in) as reader:
                with tarfile.open(fileobj=reader, mode="r:") as inner_tar:
                    try:
                        inner_tar.extractall(path=dest_dir, filter="data")
                    except TypeError:  # pragma: no cover - Python < 3.12 compatibility
                        inner_tar.extractall(path=dest_dir)

    def _extract_trial_number(self, node_id: str) -> int:
        match = self._trial_regex.search(f"_{node_id}_")
        if match is None:
            raise ValueError(f"Could not extract a trial number from node id: {node_id}")
        return int(match.group(1))

    @staticmethod
    def _parse_state_lambda(member_name: str) -> Optional[float]:
        stem = Path(member_name).stem
        maybe_lambda = stem.split("_")[-1]
        try:
            return float(maybe_lambda)
        except ValueError:
            return None

    @contextmanager
    def _open_archive(self, archive_path: Path) -> Iterator[tarfile.TarFile]:
        if archive_path.suffixes[-2:] == [".tar", ".zst"]:
            dctx = zstd.ZstdDecompressor()
            with open(archive_path, "rb") as f_in:
                with dctx.stream_reader(f_in) as reader:
                    with tarfile.open(fileobj=reader, mode="r:") as archive:
                        yield archive
            return
        with tarfile.open(archive_path, mode="r") as archive:
            yield archive

    @staticmethod
    def _archive_label_from_path(archive_path: Path) -> str:
        name = archive_path.name
        if name.endswith(".tar.zst"):
            return name[: -len(".tar.zst")]
        if name.endswith(".tar"):
            return name[: -len(".tar")]
        return archive_path.stem

    def _log(self, level: str, message: str) -> None:
        """Log through the caller's logger, or this module's when none was given.

        ``self.logger`` defaults to ``None``, and the original implementation returned
        immediately in that case -- which is why the "found no trials" and "skipping
        trial" warnings on a modern backup were invisible even to someone watching the
        run. The module logger is the fallback so nothing is ever swallowed again.
        """
        target = self.logger if self.logger is not None else logger
        log_method = getattr(target, level, None)
        if callable(log_method):
            log_method(message)


class S3TarApoProteinRMSDRunner(TarApoProteinRMSDRunner):
    """Run apo protein/binding-site RMSD analysis for S3 tar archives.

    .. deprecated::
       Reads the pre-``b3f1506`` (2026-06-30) backup format. Use ``scopererun`` /
       :class:`~amberscope.rerun.runner.S3BackupAnalysisRunner` for anything newer;
       see this module's docstring.

    Parameters
    ----------
    assume_legacy_layout : bool, default False
        Skip the modern-layout fingerprint check in :meth:`_list_archive_urls`.
    strict_trials : bool, default True
        See :class:`TarApoProteinRMSDRunner`.
    """

    def __init__(
        self,
        *,
        s3_url: str,
        output_root: Path,
        binding_site_rmsd_selection: str,
        protein_rmsd_mask: str = "protein and backbone",
        fit_selection: str | None = None,
        state_selector: str = "1.0000",
        analysis_max_cores: int = 1,
        analysis_flow_kwargs: Optional[dict[str, Any]] = None,
        reference_path: Optional[Path] = None,
        reference_topology_path: Optional[Path] = None,
        ignore_checkpoint: bool = True,
        validate_checkpoint: bool = False,
        overwrite_existing: bool = False,
        trial_topology_prefix: Optional[str] = None,
        trial_trajectory_prefix: Optional[str] = None,
        assume_legacy_layout: bool = False,
        strict_trials: bool = True,
        s3_mover: Optional[Any] = None,
        logger: Any = None,
    ) -> None:
        _warn_deprecated(type(self))
        if S3Mover is None or S3URL is None:
            raise ImportError("boto3 is not installed. Cannot use S3TarApoProteinRMSDRunner.")
        self.assume_legacy_layout = assume_legacy_layout
        super().__init__(
            archive_paths=[],
            output_root=output_root,
            binding_site_rmsd_selection=binding_site_rmsd_selection,
            protein_rmsd_mask=protein_rmsd_mask,
            fit_selection=fit_selection,
            state_selector=state_selector,
            analysis_max_cores=analysis_max_cores,
            analysis_flow_kwargs=analysis_flow_kwargs,
            reference_path=reference_path,
            reference_topology_path=reference_topology_path,
            ignore_checkpoint=ignore_checkpoint,
            validate_checkpoint=validate_checkpoint,
            overwrite_existing=overwrite_existing,
            trial_topology_prefix=trial_topology_prefix,
            trial_trajectory_prefix=trial_trajectory_prefix,
            strict_trials=strict_trials,
            logger=logger,
        )
        self.s3_url = s3_url
        self._s3_url = S3URL.parse(s3_url)
        self._s3_mover = s3_mover

    def run(self) -> list[Path]:
        """Run the whole sweep: download each S3 archive, then stage and analyse it.

        The S3 counterpart of :meth:`TarApoProteinRMSDRunner.run`; the per-archive work
        is inherited unchanged, only the listing differs.

        Returns
        -------
        list[pathlib.Path]
            One pipeline ``leaf`` directory per archive, in listing order.

        Raises
        ------
        LegacyBackupLayoutError
            When the prefix uses the post-2026-06-30 ``S3Backup`` layout.
        """
        self.output_root.mkdir(parents=True, exist_ok=True)
        leaf_dirs: list[Path] = []
        for archive_url in self._list_archive_urls():
            leaf_dirs.extend(self._run_archive(archive_url))
        return leaf_dirs

    # Deliberate signature change: the base class walks local tar paths, this
    # subclass walks ``s3://`` URLs and overrides ``run()`` to match.
    def _run_archive(self, archive_url: str) -> list[Path]:  # type: ignore[override]
        archive_label = self._archive_label_from_url(archive_url)
        archive_root = self.output_root / archive_label
        if archive_root.exists() and not self.overwrite_existing:
            self._log(
                "info",
                f"Skipping archive {archive_url} because output directory already exists: {archive_root}",
            )
            return self._collect_existing_leaf_dirs(archive_root)
        archive_root.mkdir(parents=True, exist_ok=True)

        staging_root = archive_root / "__staging__"
        if staging_root.exists():
            shutil.rmtree(staging_root)
        staging_root.mkdir(parents=True, exist_ok=True)
        local_archive = staging_root / PurePosixPath(S3URL.parse(archive_url).key).name
        leaf_dirs: list[Path] = []
        archive_succeeded = False

        try:
            self._log("info", f"Downloading archive {archive_url} -> {local_archive}")
            self._get_s3_mover().download(archive_url, str(local_archive), logger=self.logger, mode="copy")
            with self._open_archive(local_archive) as archive:
                trial_members = self._discover_trial_members(archive)
                _require_trial_members(trial_members, archive.getnames(), label=archive_label)
                for trial_number in sorted(trial_members):
                    leaf_dir = self._run_trial_from_archive(
                        archive=archive,
                        archive_label=archive_label,
                        archive_root=archive_root,
                        trial_number=trial_number,
                        member_table=trial_members[trial_number],
                    )
                    if leaf_dir is not None:
                        leaf_dirs.append(leaf_dir)
            archive_succeeded = True
        finally:
            trial_stage_root = archive_root / "__trial_stage__"
            if archive_succeeded:
                if local_archive.exists():
                    local_archive.unlink()
                if staging_root.exists():
                    shutil.rmtree(staging_root)
                if trial_stage_root.exists():
                    shutil.rmtree(trial_stage_root)
            else:
                self._log(
                    "warning",
                    f"Preserving failed archive staging for debugging under {archive_root}",
                )

        return leaf_dirs

    def _get_s3_mover(self) -> Any:
        if self._s3_mover is None:
            self._s3_mover = S3Mover(self.s3_url)
        return self._s3_mover

    def _list_archive_urls(self) -> list[str]:
        """List the legacy archives under the prefix, refusing a modern tree.

        Same contract, and the same historical silent failure, as
        :meth:`S3TarZekeAnalysisRunner._list_archive_urls`.

        Raises
        ------
        FileNotFoundError
            When the prefix holds no objects at all.
        LegacyBackupLayoutError
            When the prefix has the post-``b3f1506`` directory-tree shape.
        """
        mover = self._get_s3_mover()
        paginator = mover.s3_client.get_paginator("list_objects_v2")
        all_keys: list[str] = []
        archive_urls: list[str] = []
        for page in paginator.paginate(Bucket=self._s3_url.bucket, Prefix=self._s3_url.key):
            for obj in page.get("Contents", []):
                key = obj["Key"]
                if key.endswith("/"):
                    continue
                all_keys.append(key)
                if any(key.endswith(suffix) for suffix in self.archive_suffixes):
                    archive_urls.append(f"s3://{self._s3_url.bucket}/{key}")

        if not all_keys:
            raise FileNotFoundError(f"No objects found at {self.s3_url}.")
        _check_backup_fingerprint(
            all_keys,
            self._s3_url.key,
            url=self.s3_url,
            assume_legacy_layout=self.assume_legacy_layout,
        )
        return sorted(archive_urls)

    @staticmethod
    def _archive_label_from_url(archive_url: str) -> str:
        key_name = PurePosixPath(S3URL.parse(archive_url).key).name
        if key_name.endswith(".tar.zst"):
            return key_name[: -len(".tar.zst")]
        if key_name.endswith(".tar"):
            return key_name[: -len(".tar")]
        return Path(key_name).stem
