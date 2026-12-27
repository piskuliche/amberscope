"""Hydration-pocket analysis via the optional ``watpocket`` Python bindings.

Migrated whole-file out of ``amberstudio.worknodes.watpocket``: watpocket is a
trajectory-analysis capability, and its ``WatpocketCSVFile`` output is already an
optional input of :class:`~amberscope.worknodes.analysis.report.AnalysisHTMLReport`.
The class name is unchanged so existing callers and flows keep resolving.
"""

import csv
import logging
from pathlib import Path
from typing import Any, Literal, Optional, Union

import MDAnalysis as mda

try:
    import watpocket
except ImportError:
    watpocket = None

from amberstudio.artifacts import (
    ArtifactContainer,
    ArtifactRegistry,
    BaseComplexStructureFile,
    BaseTargetStructureFile,
    BaseTopologyFile,
    BaseTrajectoryFile,
    PythonScript,
    BaseStructureFile,
)
from amberstudio.primitives import dirpath_t
from amberstudio.worknodes import BaseSingleWorkNode, worknodehelper

from amberscope.analysis import write_manifest
from amberscope.artifacts.analysis import WatpocketCSVFile, WatpocketDrawPDB

__all__ = ("Watpocket", "WATPOCKET_CSV_HEADER")

#: Canonical column contract of :class:`WatpocketCSVFile`.
#:
#: ``time_ps`` is what makes pocket hydration a *trial metric* rather than a
#: table nobody can aggregate: :class:`~amberscope.worknodes.trialcollect.ScopeTrialCollector`
#: only consumes CSVs that carry a frame axis, and the report otherwise has to
#: fall back to plotting against frame index.  Structure mode writes this
#: directly; trajectory mode normalizes the external ``watpocket`` package's
#: output onto it after the call.
WATPOCKET_CSV_HEADER: tuple[str, ...] = ("frame", "time_ps", "water_count", "water_resids")

#: Historical column names, mapped onto :data:`WATPOCKET_CSV_HEADER`.
_LEGACY_COLUMN_ALIASES: dict[str, str] = {
    "total_count": "water_count",
    "resnums": "water_resids",
}


@worknodehelper(
    file_exists=True,
    input_artifact_types=(
        BaseTopologyFile,
        BaseTrajectoryFile,
        BaseComplexStructureFile,
        BaseTargetStructureFile,
    ),
    output_artifact_types=(WatpocketCSVFile, WatpocketDrawPDB, PythonScript),
    need_all_input_artifacts=False,
)
class Watpocket(BaseSingleWorkNode):
    """Count and locate waters occupying a defined pocket, per frame.

    Wraps the optional ``watpocket`` Python bindings, dispatching on what the node
    was handed: a structure alone, or a topology plus a trajectory.  Writes
    :class:`~amberscope.artifacts.analysis.WatpocketCSVFile` (the per-frame water
    count and the occupying residue ids),
    :class:`~amberscope.artifacts.analysis.WatpocketDrawPDB` when ``draw="pdb"``,
    and the generated ``PythonScript``.

    Parameters
    ----------
    wnid : str
        Work node id.
    resnums : list[str], optional
        Explicit residue numbers defining the pocket.  Converted to CSV text
        before being handed to watpocket's selector parser.  Give this or
        ``selection``.
    selection : str, optional
        Residue selection defining the pocket, as an alternative to ``resnums``.
        Give this or ``resnums``.
    draw : ``"pdb"``, ``"py"`` or ``"none"``, default ``"none"``
        Whether watpocket should also emit a drawable representation of the pocket.
    *args, **kwargs
        Forwarded to :class:`~amberstudio.worknodes.BaseSingleWorkNode`.  Pass
        ``compute=ResourceRequest(cores=n)`` to run watpocket's trajectory mode on
        ``n`` threads; the scheduler allocates the same ``n`` cores.

    Raises
    ------
    ImportError
        If ``watpocket`` is not importable.  It is an optional dependency --
        install ``amberscope[watpocket]``.  Raised from ``__init__``, never from
        ``_run``.
    ValueError
        If neither ``resnums`` nor ``selection`` is given.

    Notes
    -----
    **``time_ps`` is what makes pocket hydration a trial metric.**  The CSV header
    is pinned by :data:`WATPOCKET_CSV_HEADER` = ``("frame", "time_ps",
    "water_count", "water_resids")``.  Structure mode writes it directly, with
    ``time_ps = 0.0`` since a structure has no clock.  Trajectory mode cannot: that
    CSV is written by the external ``watpocket`` package, so
    ``_normalize_trajectory_csv`` rewrites it in place afterwards, mapping frames to
    times through ``mda.Universe.trajectory`` and renaming legacy columns.

    Normalization **never fails the node**.  By the time it runs, watpocket has
    already done its work; an unrecognizable CSV is left untouched and logged as a
    warning rather than discarding a completed analysis.

    ``water_count`` is a per-frame count and *is* collected by
    :class:`~amberscope.worknodes.trialcollect.ScopeTrialCollector`;
    ``water_resids`` is an identifier column and is not.
    :data:`amberscope.analysis.schema.SCHEMAS` is the authority.

    **Periodic images are not applied** (checked with ``watpocket`` 0.1.7).  The
    package tests the stored water coordinates against the pocket hull.  In a
    trajectory written with wrapping on (``iwrap=1``), a water that occupies the
    pocket through a periodic image is stored elsewhere in the cell and is not
    counted, so ``water_count`` is typically an undercount; if the protein itself is
    split across the cell the hull is wrong and the count can err either way.
    Re-image the trajectory around the protein before this node when the count
    matters.

    Examples
    --------
    >>> from amberscope.worknodes import Watpocket, WATPOCKET_CSV_HEADER
    >>> WATPOCKET_CSV_HEADER
    ('frame', 'time_ps', 'water_count', 'water_resids')

    >>> node = Watpocket(  # doctest: +SKIP
    ...     "watpocket_t0", resnums=["45", "46", "88"], draw="pdb",
    ... )
    """

    def __init__(
        self,
        wnid: str,
        *args,
        resnums: Optional[list[str]] = None,
        selection: Optional[str] = None,
        draw: Literal["pdb", "py", "none"] = "none",
        **kwargs,
    ) -> None:
        super().__init__(
            wnid=wnid,
            *args,
            **kwargs,
        )
        node_logger = self.node_logger or logging.getLogger(__name__)
        if watpocket is None:
            err_msg = "watpocket is not installed. Cannot use this worknode."
            node_logger.error(err_msg)
            raise ImportError(err_msg)
        if resnums is None and selection is None:
            err_msg = "Watpocket requires either explicit resnums or a residue selection."
            node_logger.error(err_msg)
            raise ValueError(err_msg)

        self.resnums = resnums
        self.selection = selection
        self.draw = draw

    def _run(
        self,
        *,
        cwd: dirpath_t,
        sysname: str,
        **kwargs,
    ) -> Any:
        del cwd
        del kwargs

        csv_out = Path(self.work_dir) / f"{WatpocketCSVFile.prefix}_{sysname}{WatpocketCSVFile.suffix}"

        draw_artifact_type = self._resolve_draw_output()
        draw_out = (
            Path(self.work_dir) / f"{draw_artifact_type.prefix}_{sysname}{draw_artifact_type.suffix}"
            if draw_artifact_type is not None
            else None
        )

        if self.skippable and self._try_and_skip(sysname, csv_out=csv_out, draw_out=draw_out):
            return self.output_artifacts  # type: ignore[has-type]

        traj_mode = False
        try:
            in_str: BaseStructureFile = self.input_artifacts["BaseStructureFile"]
        except KeyError:
            try:
                in_top = self.input_artifacts["BaseTopologyFile"]
                in_traj = self.input_artifacts["BaseTrajectoryFile"]
                traj_mode = True
                if self.draw == "py":
                    err_msg = "Cannot use PyMOL draw output in trajectory mode. Only 'pdb'."
                    self.node_logger.error(err_msg)
                    raise ValueError(err_msg)
            except KeyError:
                err_msg = (
                    "Invalid watpocket inputs: provide either a single structure (BaseComplexStructureFile or "
                    "BaseTargetStructureFile) or exactly BaseTopologyFile + BaseTrajectoryFile."
                )
                self.node_logger.error(err_msg)
                raise ValueError(err_msg)
        resolved_resnums = self._resolve_resnums(in_top if traj_mode else in_str, in_traj if traj_mode else None)
        selectors = watpocket.parse_residue_selectors(",".join(resolved_resnums))

        if traj_mode:
            self.node_logger.info(
                f"Watpocket mode: trajectory (topology={in_top.filepath}, trajectory={in_traj.filepath})"
            )
            summary = watpocket.analyze_trajectory_files(
                str(in_top.filepath),
                str(in_traj.filepath),
                selectors,
                str(csv_out),
                str(draw_out) if draw_out is not None else None,
                self.compute.cores,
            )
            self.node_logger.info(
                f"Watpocket trajectory mode: processed={summary.frames_processed}, "
                f"successful={summary.frames_successful}, skipped={summary.frames_skipped}, "
                f"threads={self.compute.cores}"
            )
            if summary.has_skipped_frames:
                self.node_logger.warning(
                    f"Watpocket skipped {len(summary.skipped_frame_warnings)} frame(s): "
                    f"{summary.skipped_frame_warnings}"
                )
            # The CSV is written by the external package, so the canonical
            # header can only be imposed after the call.
            self._normalize_trajectory_csv(
                csv_out,
                mda.Universe(str(in_top.filepath), str(in_traj.filepath)),
            )
        else:
            self.node_logger.info(f"Watpocket mode: structure (structure={in_str.filepath})")
            if Path(in_str.filepath).suffix.lower() != ".pdb":
                err_msg = f"Structure mode only supports '.pdb' inputs. Got: {in_str.filepath}"
                self.node_logger.error(err_msg)
                raise ValueError(err_msg)
            result = watpocket.analyze_structure_file(str(in_str.filepath), selectors)
            self._write_structure_csv(csv_out, result.water_residue_ids)

            if draw_out is not None:
                if draw_out.suffix == PythonScript.suffix:
                    watpocket.write_pymol_draw_script(
                        str(in_str.filepath),
                        str(draw_out),
                        result.hull.edges,
                        result.water_residue_ids,
                    )
                elif draw_out.suffix == WatpocketDrawPDB.suffix:
                    watpocket.write_hull_pdb(
                        str(draw_out),
                        result.hull,
                        result.water_atoms_for_pdb,
                    )
                else:
                    err_msg = "Structure mode draw output must be 'py' or 'pdb'."
                    self.node_logger.error(err_msg)
                    raise ValueError(err_msg)

        self.output_artifacts = self.fill_output_artifacts(sysname, csv_out=csv_out, draw_out=draw_out)
        return self.output_artifacts

    def _resolve_resnums(
        self,
        primary_input: BaseStructureFile | BaseTopologyFile,
        trajectory_input: Optional[BaseTrajectoryFile] = None,
    ) -> list[str]:
        if self.resnums is not None:
            return [str(resnum) for resnum in self.resnums]

        assert self.selection is not None
        if trajectory_input is None:
            universe = mda.Universe(primary_input.filepath)
        else:
            universe = mda.Universe(primary_input.filepath, trajectory_input.filepath)
        selected_atoms = universe.select_atoms(self.selection)
        if len(selected_atoms) == 0:
            err_msg = f"Watpocket selection matched 0 atoms: {self.selection}"
            self.node_logger.error(err_msg)
            raise ValueError(err_msg)

        residue_ids = sorted({str(int(residue.resid)) for residue in selected_atoms.residues}, key=int)
        if len(residue_ids) == 0:
            err_msg = f"Watpocket selection matched atoms but no residues: {self.selection}"
            self.node_logger.error(err_msg)
            raise ValueError(err_msg)
        return residue_ids

    def _artifact_paths(self, base_type_name: str) -> list[Path]:
        try:
            artifact_or_list = self.input_artifacts[base_type_name]
        except KeyError:
            return []
        if isinstance(artifact_or_list, list):
            return [Path(artifact) for artifact in artifact_or_list]
        return [Path(artifact_or_list)]

    def _resolve_draw_output(self) -> Optional[Union[type[PythonScript], type[WatpocketDrawPDB]]]:
        if self.draw == "none":
            return None
        if self.draw == "py":
            return PythonScript
        if self.draw == "pdb":
            return WatpocketDrawPDB
        err_msg = "Unsupported draw option. Use one of: 'pdb', 'py', 'none'."
        self.node_logger.error(err_msg)
        raise ValueError(err_msg)

    @staticmethod
    def _write_structure_csv(output_csv: Path, water_residue_ids: list[int]) -> None:
        """Write the single-frame structure-mode CSV on the canonical header.

        A structure has no trajectory clock, so ``time_ps`` is ``0.0``.  The
        column is still written: its presence is what lets the collector treat
        this file as a frame-indexed series at all.
        """
        output_csv.parent.mkdir(parents=True, exist_ok=True)
        with output_csv.open("w", encoding="utf-8", newline="") as handle:
            writer = csv.writer(handle)
            writer.writerow(list(WATPOCKET_CSV_HEADER))
            writer.writerow(
                [
                    0,
                    0.0,
                    len(water_residue_ids),
                    " ".join(str(resid) for resid in water_residue_ids),
                ]
            )

    def _normalize_trajectory_csv(self, output_csv: Path, universe: "mda.Universe") -> None:
        """Rewrite the external package's CSV onto :data:`WATPOCKET_CSV_HEADER`.

        Trajectory-mode CSVs are written by the ``watpocket`` package itself, so
        the canonical header can only be imposed afterwards.  The frame numbers
        it emits are mapped to times through ``universe.trajectory``.

        Normalization never fails the node: a watpocket CSV that cannot be
        normalized is still a valid analysis output, it just cannot become a
        trial metric.  That is logged as a warning.
        """
        try:
            with output_csv.open(newline="", encoding="utf-8") as handle:
                reader = csv.DictReader(handle)
                fieldnames = list(reader.fieldnames or [])
                rows = [dict(row) for row in reader]
        except OSError as exc:
            self.node_logger.warning(f"Could not read watpocket CSV for normalization: {exc}")
            return

        if not fieldnames:
            self.node_logger.warning(f"Watpocket CSV '{output_csv.name}' is empty; leaving it untouched.")
            return
        if "frame" not in fieldnames:
            self.node_logger.warning(
                f"Watpocket CSV '{output_csv.name}' carries no 'frame' column "
                f"(got {fieldnames}). Leaving it untouched: it cannot become a trial metric."
            )
            return

        frame_times = self._frame_times(universe)
        renamed = [_LEGACY_COLUMN_ALIASES.get(name, name) for name in fieldnames]
        header = ["frame", "time_ps"] + [name for name in renamed if name != "frame"]

        with output_csv.open("w", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(handle, fieldnames=header)
            writer.writeheader()
            for row in rows:
                record = {_LEGACY_COLUMN_ALIASES.get(name, name): value for name, value in row.items()}
                try:
                    frame_number = int(float(record["frame"]))
                except (KeyError, TypeError, ValueError):
                    frame_number = -1
                record["time_ps"] = frame_times.get(frame_number, "")
                writer.writerow({name: record.get(name, "") for name in header})

        self.node_logger.info(
            f"Normalized watpocket CSV '{output_csv.name}' onto {list(WATPOCKET_CSV_HEADER)}, "
            f"mapping {len(rows)} frame(s) to trajectory times."
        )

    @staticmethod
    def _frame_times(universe: "mda.Universe") -> dict[int, float]:
        """Return ``{frame_number: time_ps}`` for every frame of the trajectory."""
        return {int(ts.frame): float(ts.time) for ts in universe.trajectory}

    def _try_and_skip(self, sysname: str, *, csv_out: Path, draw_out: Optional[Path]) -> bool:
        if self.skippable:
            try:
                self.output_artifacts = self.fill_output_artifacts(
                    sysname,
                    csv_out=csv_out,
                    draw_out=draw_out,
                )
                self.node_logger.info(f"Skipped {self.id} WorkNode.")
                return True
            except (FileNotFoundError, ValueError) as e:
                self.node_logger.debug(f"Can't skip {self.id}. Got: {e}")
        return False

    def fill_output_artifacts(
        self,
        sysname: str,
        *,
        csv_out: Path,
        draw_out: Optional[Path] = None,
    ) -> ArtifactContainer:
        """Resolve the watpocket outputs and describe them in a scope manifest.

        The manifest is *derived* from the artifacts assembled here, so it is
        regenerated on every call -- including the ``_try_and_skip`` call, which
        keeps a completed node skippable.
        """
        if not csv_out.exists():
            err_msg = f"Expected watpocket CSV output not found: {csv_out}"
            self.node_logger.error(err_msg)
            raise FileNotFoundError(err_msg)

        artifacts: list[Any] = [WatpocketCSVFile(csv_out)]
        if draw_out is not None:
            if not draw_out.exists():
                err_msg = f"Expected watpocket draw output not found: {draw_out}"
                self.node_logger.error(err_msg)
                raise FileNotFoundError(err_msg)
            artifacts.append(ArtifactRegistry.create_instance_by_filename(draw_out))

        container = ArtifactContainer(sysname, artifacts)
        write_manifest(Path(self.work_dir), container, sysname=sysname, node_id=self.id)
        return container
