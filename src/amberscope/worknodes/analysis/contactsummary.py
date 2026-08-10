import logging
import os
from importlib.util import find_spec
from pathlib import Path
from typing import Any, Optional

import numpy as np
from scipy.stats import t as student_t
import pandas as pd

from amberstudio.artifacts import ArtifactContainer
from amberstudio.primitives import dirpath_t, filepath_t
from amberstudio.worknodes import BaseSingleWorkNode, worknodehelper
from amberstudio.worknodes.analysis.common import (
    build_block_slices,
    labeled_output_path,
    validate_analysis_label,
    validate_block_config,
)

from amberscope.analysis import write_manifest
from amberscope.artifacts.analysis import (
    ContactBarcodePlotPNG,
    ContactFrequencyBlockSummaryCSVFile,
    ContactFrequencySummaryCSVFile,
    ProLIFContactsCSVFile,
)

from amberscope.worknodes.analysis.prolifcontacts import _prolif_contacts_to_long_dataframe

__all__ = (
    "ContactFrequencySummary",
    "ContactBarcodePlot",
)


@worknodehelper(
    file_exists=True,
    input_artifact_types=(ProLIFContactsCSVFile,),
    output_artifact_types=(
        ContactFrequencySummaryCSVFile,
        ContactFrequencyBlockSummaryCSVFile,
    ),
)
class ContactFrequencySummary(BaseSingleWorkNode):
    """Reduce a ProLIF contact table to occupancy-based summaries."""

    def __init__(
        self,
        wnid: str,
        *args,
        min_occupancy: float = 0.0,
        top_n: Optional[int] = None,
        block_average: bool = False,
        n_blocks: Optional[int] = None,
        block_size: Optional[int] = None,
        confidence_level: float = 0.95,
        analysis_label: Optional[str] = None,
        **kwargs,
    ) -> None:
        super().__init__(wnid=wnid, *args, **kwargs)
        node_logger = self.node_logger or logging.getLogger(__name__)
        if not 0.0 <= min_occupancy <= 1.0:
            err_msg = f"min_occupancy must be between 0 and 1. Got: {min_occupancy}"
            node_logger.error(err_msg)
            raise ValueError(err_msg)
        if top_n is not None and top_n < 1:
            err_msg = f"top_n must be >= 1 or None. Got: {top_n}"
            node_logger.error(err_msg)
            raise ValueError(err_msg)
        validate_block_config(
            block_average=block_average,
            n_blocks=n_blocks,
            block_size=block_size,
            confidence_level=confidence_level,
        )
        self.analysis_label = validate_analysis_label(analysis_label)
        self.min_occupancy = min_occupancy
        self.top_n = top_n
        self.block_average = block_average
        self.n_blocks = n_blocks
        self.block_size = block_size
        self.confidence_level = confidence_level

    def _run(self, *, cwd: dirpath_t, sysname: str, binpath: Optional[filepath_t] = None, **kwargs) -> Any:
        out_csv = labeled_output_path(self.work_dir, ContactFrequencySummaryCSVFile, self.analysis_label)
        out_block_csv = (
            labeled_output_path(self.work_dir, ContactFrequencyBlockSummaryCSVFile, self.analysis_label)
            if self.block_average
            else None
        )
        if self.skippable and self._try_and_skip(sysname, out_csv=out_csv, out_block_csv=out_block_csv):
            return self.output_artifacts  # type: ignore[has-type]

        in_csv = Path(self.input_artifacts["ProLIFContactsCSVFile"])
        long_df = _prolif_contacts_to_long_dataframe(in_csv)
        summary_df = (
            long_df.groupby(["ligand", "protein", "interaction", "atoms"], dropna=False)["present"]
            .agg(["sum", "mean"])
            .reset_index()
            .rename(columns={"sum": "n_frames", "mean": "occupancy_fraction"})
        )
        summary_df = summary_df[summary_df["occupancy_fraction"] >= self.min_occupancy].copy()
        summary_df["occupancy_percent"] = 100.0 * summary_df["occupancy_fraction"]
        summary_df["contact_label"] = summary_df["protein"].astype(str) + "|" + summary_df["interaction"].astype(str)
        summary_df.sort_values(
            by=["occupancy_fraction", "protein", "interaction", "atoms"],
            ascending=[False, True, True, True],
            inplace=True,
        )
        if self.top_n is not None:
            summary_df = summary_df.head(self.top_n)
        summary_df.to_csv(out_csv, index=False)

        if self.block_average:
            block_csv = out_block_csv
            assert block_csv is not None
            unique_frames = np.array(sorted(long_df["frame"].unique()), dtype=float)
            frame_slices = build_block_slices(len(unique_frames), n_blocks=self.n_blocks, block_size=self.block_size)
            block_rows: list[dict[str, Any]] = []
            for block_index, (start, end) in enumerate(frame_slices):
                frame_subset = set(unique_frames[start:end].astype(int))
                block_df = long_df[long_df["frame"].isin(frame_subset)]
                occupancy_df = (
                    block_df.groupby(["ligand", "protein", "interaction", "atoms"], dropna=False)["present"]
                    .mean()
                    .reset_index(name="block_mean")
                )
                occupancy_df["block_index"] = block_index
                occupancy_df["block_start_frame"] = int(unique_frames[start])
                occupancy_df["block_end_frame"] = int(unique_frames[end - 1])
                occupancy_df["block_n_samples"] = len(frame_subset)
                block_rows.extend(occupancy_df.to_dict(orient="records"))
            block_df = pd.DataFrame(block_rows)
            summary_rows = []
            for key, group in block_df.groupby(["ligand", "protein", "interaction", "atoms"], dropna=False):
                block_means = group["block_mean"].to_numpy(dtype=float)
                mean_value = float(np.mean(block_means))
                sd_block_means = float(np.std(block_means, ddof=1))
                sem_block_means = float(sd_block_means / np.sqrt(len(block_means)))
                t_critical = float(student_t.ppf((1.0 + self.confidence_level) / 2.0, df=len(block_means) - 1))
                half_width = float(t_critical * sem_block_means)
                for _, row in group.iterrows():
                    summary_rows.append(
                        {
                            "ligand": key[0],
                            "protein": key[1],
                            "interaction": key[2],
                            "atoms": key[3],
                            "contact_label": f"{key[1]}|{key[2]}",
                            "block_index": int(row["block_index"]),
                            "block_start_frame": int(row["block_start_frame"]),
                            "block_end_frame": int(row["block_end_frame"]),
                            "block_n_samples": int(row["block_n_samples"]),
                            "n_blocks": len(frame_slices),
                            "n_samples_used": frame_slices[-1][1],
                            "confidence_level": self.confidence_level,
                            "block_mean": float(row["block_mean"]),
                            "mean": mean_value,
                            "sd_block_means": sd_block_means,
                            "sem_block_means": sem_block_means,
                            "t_critical": t_critical,
                            "ci_low": mean_value - half_width,
                            "ci_high": mean_value + half_width,
                        }
                    )
            pd.DataFrame(summary_rows).to_csv(block_csv, index=False)
            out_block_csv = block_csv

        self.output_artifacts = self.fill_output_artifacts(sysname, out_csv=out_csv, out_block_csv=out_block_csv)
        return self.output_artifacts

    def _try_and_skip(self, sysname: str, *, out_csv: Path, out_block_csv: Optional[Path]) -> bool:
        if self.skippable:
            try:
                self.output_artifacts = self.fill_output_artifacts(
                    sysname, out_csv=out_csv, out_block_csv=out_block_csv
                )
                self.node_logger.info(f"Skipped {self.id} WorkNode.")
                return True
            except (FileNotFoundError, ValueError) as exc:
                self.node_logger.debug(f"Can't skip {self.id}. Got: {exc}")
        return False

    def fill_output_artifacts(self, sysname: str, *, out_csv: Path, out_block_csv: Optional[Path]) -> ArtifactContainer:
        """Resolve this node's outputs and describe them in a scope manifest.

        The manifest is *derived* from the artifacts assembled here, so it is
        regenerated on every call -- including the ``_try_and_skip`` call, which
        keeps a completed node skippable.
        """
        if not out_csv.exists():
            err_msg = f"Expected ContactFrequencySummary output not found: {out_csv}"
            self.node_logger.error(err_msg)
            raise FileNotFoundError(err_msg)
        artifacts: list[Any] = [ContactFrequencySummaryCSVFile(out_csv)]
        if self.block_average:
            if out_block_csv is None or not out_block_csv.exists():
                err_msg = f"Expected ContactFrequencySummary block-summary output not found: {out_block_csv}"
                self.node_logger.error(err_msg)
                raise FileNotFoundError(err_msg)
            artifacts.append(ContactFrequencyBlockSummaryCSVFile(out_block_csv))
        container = ArtifactContainer(sysname, artifacts)
        write_manifest(self.work_dir, container, sysname=sysname, node_id=self.id)
        return container


@worknodehelper(
    file_exists=True,
    input_artifact_types=(ProLIFContactsCSVFile,),
    output_artifact_types=(ContactBarcodePlotPNG),
)
class ContactBarcodePlot(BaseSingleWorkNode):
    """Render a barcode heatmap for the most persistent ProLIF contacts."""

    def __init__(
        self,
        wnid: str,
        *args,
        top_n: int = 20,
        min_occupancy: float = 0.0,
        analysis_label: Optional[str] = None,
        **kwargs,
    ) -> None:
        super().__init__(wnid=wnid, *args, **kwargs)
        node_logger = self.node_logger or logging.getLogger(__name__)
        if find_spec("matplotlib") is None:
            err_msg = (
                "matplotlib is required by amberscope but is not importable. "
                "Cannot use this worknode. Reinstall with: pip install amberscope"
            )
            node_logger.error(err_msg)
            raise ImportError(err_msg)
        if top_n < 1:
            err_msg = f"top_n must be >= 1. Got: {top_n}"
            node_logger.error(err_msg)
            raise ValueError(err_msg)
        if not 0.0 <= min_occupancy <= 1.0:
            err_msg = f"min_occupancy must be between 0 and 1. Got: {min_occupancy}"
            node_logger.error(err_msg)
            raise ValueError(err_msg)
        self.analysis_label = validate_analysis_label(analysis_label)
        self.top_n = top_n
        self.min_occupancy = min_occupancy

    def _run(self, *, cwd: dirpath_t, sysname: str, binpath: Optional[filepath_t] = None, **kwargs) -> Any:
        del cwd
        del binpath
        del kwargs

        out_png = labeled_output_path(self.work_dir, ContactBarcodePlotPNG, self.analysis_label)
        if self.skippable and self._try_and_skip(sysname, out_png=out_png):
            return self.output_artifacts  # type: ignore[has-type]

        long_df = _prolif_contacts_to_long_dataframe(Path(self.input_artifacts["ProLIFContactsCSVFile"]))
        long_df["contact_label"] = long_df["protein"].astype(str) + "|" + long_df["interaction"].astype(str)
        occupancy = long_df.groupby("contact_label", dropna=False)["present"].mean().sort_values(ascending=False)
        occupancy = occupancy[occupancy >= self.min_occupancy].head(self.top_n)
        selected = long_df[long_df["contact_label"].isin(occupancy.index)].copy()
        matrix = (
            selected.pivot_table(
                index="contact_label",
                columns="frame",
                values="present",
                aggfunc="max",
                fill_value=False,
            )
            .reindex(occupancy.index)
            .astype(float)
        )

        mpl_dir = self.work_dir / ".mplconfig"
        mpl_dir.mkdir(parents=True, exist_ok=True)
        os.environ.setdefault("MPLCONFIGDIR", str(mpl_dir))
        os.environ.setdefault("MPLBACKEND", "Agg")
        import matplotlib.pyplot as plt

        fig, ax = plt.subplots(figsize=(10, max(2.0, 0.4 * max(1, len(matrix.index)))))
        if matrix.empty:
            ax.text(0.5, 0.5, "No contacts passed the occupancy threshold", ha="center", va="center")
            ax.set_axis_off()
        else:
            ax.imshow(matrix.to_numpy(), aspect="auto", interpolation="nearest", cmap="Greys")
            ax.set_yticks(np.arange(len(matrix.index)))
            ax.set_yticklabels(matrix.index)
            ax.set_xticks(np.arange(len(matrix.columns)))
            ax.set_xticklabels(matrix.columns.astype(str), rotation=90)
            ax.set_xlabel("Frame")
            ax.set_ylabel("Contact")
        fig.tight_layout()
        fig.savefig(out_png, dpi=200, bbox_inches="tight")
        plt.close(fig)

        self.output_artifacts = self.fill_output_artifacts(sysname, out_png=out_png)
        return self.output_artifacts

    def _try_and_skip(self, sysname: str, *, out_png: Path) -> bool:
        if self.skippable:
            try:
                self.output_artifacts = self.fill_output_artifacts(sysname, out_png=out_png)
                self.node_logger.info(f"Skipped {self.id} WorkNode.")
                return True
            except (FileNotFoundError, ValueError) as exc:
                self.node_logger.debug(f"Can't skip {self.id}. Got: {exc}")
        return False

    def fill_output_artifacts(self, sysname: str, *, out_png: Path) -> ArtifactContainer:
        """Resolve the barcode PNG and describe it in a scope manifest.

        A PNG is ``ROW_SCOPE_OPAQUE``: the manifest records its ``content_type``
        and nothing else.  Opaque outputs are *described*, never converted.
        """
        if not out_png.exists():
            err_msg = f"Expected ContactBarcodePlot output not found: {out_png}"
            self.node_logger.error(err_msg)
            raise FileNotFoundError(err_msg)
        artifacts: list[Any] = [ContactBarcodePlotPNG(out_png)]
        container = ArtifactContainer(sysname, artifacts)
        write_manifest(self.work_dir, container, sysname=sysname, node_id=self.id)
        return container
