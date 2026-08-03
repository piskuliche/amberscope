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

from amberscope.artifacts.analysis import WatpocketCSVFile, WatpocketDrawPDB

__all__ = ("Watpocket",)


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
    """Run watpocket analysis using its Python bindings for structure or trajectory inputs."""

    def __init__(
        self,
        wnid: str,
        *args,
        resnums: Optional[list[str]] = None,
        selection: Optional[str] = None,
        draw: Literal["pdb", "py", "none"] = "none",
        min_cores: int = 1,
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
        if min_cores < 1:
            err_msg = f"min_cores must be >= 1. Got: {min_cores}"
            node_logger.error(err_msg)
            raise ValueError(err_msg)
        if resnums is None and selection is None:
            err_msg = "Watpocket requires either explicit resnums or a residue selection."
            node_logger.error(err_msg)
            raise ValueError(err_msg)

        self.resnums = resnums
        self.selection = selection
        self.draw = draw
        self.min_cores = min_cores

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
                self.min_cores,
            )
            self.node_logger.info(
                f"Watpocket trajectory mode: processed={summary.frames_processed}, "
                f"successful={summary.frames_successful}, skipped={summary.frames_skipped}, "
                f"threads={self.min_cores}"
            )
            if summary.has_skipped_frames:
                self.node_logger.warning(
                    f"Watpocket skipped {len(summary.skipped_frame_warnings)} frame(s): "
                    f"{summary.skipped_frame_warnings}"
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
        output_csv.parent.mkdir(parents=True, exist_ok=True)
        with output_csv.open("w", encoding="utf-8", newline="") as handle:
            writer = csv.writer(handle)
            writer.writerow(["frame", "resnums", "total_count"])
            writer.writerow([1, " ".join(str(resid) for resid in water_residue_ids), len(water_residue_ids)])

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
        if not csv_out.exists():
            err_msg = f"Expected watpocket CSV output not found: {csv_out}"
            self.node_logger.error(err_msg)
            raise FileNotFoundError(err_msg)

        artifacts = [WatpocketCSVFile(csv_out)]
        if draw_out is not None:
            if not draw_out.exists():
                err_msg = f"Expected watpocket draw output not found: {draw_out}"
                self.node_logger.error(err_msg)
                raise FileNotFoundError(err_msg)
            artifacts.append(ArtifactRegistry.create_instance_by_filename(draw_out))

        return ArtifactContainer(sysname, artifacts)
