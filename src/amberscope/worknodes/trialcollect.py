"""Funnel worknode that rolls per-trial analysis outputs into trial-indexed CSVs.

``ScopeTrialCollector`` is the aggregation counterpart of the DAG injector: the
injector fans one analysis chain out per ``(target, window)``, and this node
funnels every one of those chains back into a single long-format CSV per system
plus a statistics table.

Structural model: ``amberstudio.worknodes.analysis.energyterms.CollectDataIntoCSV``.
Like that node it sets ``takes_multiple_artifacts`` / ``takes_multiple_nodes``
so the scheduler's ancestor-collision guard permits many predecessors emitting
the same artifact types.

Trial identity is **never** re-derived from node ids when a provenance mapping
is supplied: ``inject_analysis`` passes ``provenance={node_id: TrialKey}`` built
from the live ``LambdaMDRun``/``MDRun`` instances.  The wnid regex fallback
exists only for hand-wired graphs.
"""

from __future__ import annotations

import csv
import math
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Mapping, Optional, Sequence

from amberstudio.artifacts import ArtifactContainer
from amberstudio.artifacts.analysis import (
    BindingSiteRMSDBlockSummaryCSVFile,
    BindingSiteRMSDDataFile,
    BindingSiteRMSFBlockSummaryCSVFile,
    BindingSiteRMSFCSVFile,
    LigandRMSDBlockSummaryCSVFile,
    LigandRMSDDataFile,
    ProteinLigandHBondBlockSummaryCSVFile,
    ProteinLigandHBondCSVFile,
    ProteinRMSDBlockSummaryCSVFile,
    ProteinRMSDDataFile,
)
from amberstudio.artifacts.baseartifact import BaseArtifact
from amberstudio.primitives import WorkNodeRunningError, dirpath_t
from amberstudio.worknodes import BaseFunnelWorkNode, worknodehelper

from amberscope.artifacts.analysis import (
    ContactFrequencyBlockSummaryCSVFile,
    ContactFrequencySummaryCSVFile,
    LigandRotatableBondDihedralsCSVFile,
    ProLIFContactsCSVFile,
    ProteinLigandSaltBridgeCSVFile,
    ProteinLigandWaterBridgeCSVFile,
    ScopeTrialStatsCSV,
    ScopeTrialSummaryCSV,
    WatpocketCSVFile,
)

__all__ = ("ScopeTrialCollector", "SUMMARY_HEADER", "STATS_HEADER")

#: Column contract of :class:`ScopeTrialSummaryCSV`.
SUMMARY_HEADER: tuple[str, ...] = (
    "env",
    "trial",
    "stage",
    "lambda",
    "metric",
    "frame",
    "time_ps",
    "value",
)

#: Column contract of :class:`ScopeTrialStatsCSV`.
STATS_HEADER: tuple[str, ...] = (
    "env",
    "trial",
    "stage",
    "lambda",
    "metric",
    "n",
    "mean",
    "std",
    "sem",
    "ci_low",
    "ci_high",
    "trial_spread_std",
    "trial_spread_range",
)

_KEY_COLUMNS = ("frame", "time_ps")

_TIME_SERIES_DAT_TYPES: tuple[type, ...] = (
    LigandRMSDDataFile,
    ProteinRMSDDataFile,
    BindingSiteRMSDDataFile,
)

_CSV_TYPES: tuple[type, ...] = (
    LigandRMSDBlockSummaryCSVFile,
    ProteinRMSDBlockSummaryCSVFile,
    BindingSiteRMSDBlockSummaryCSVFile,
    BindingSiteRMSFCSVFile,
    BindingSiteRMSFBlockSummaryCSVFile,
    ProteinLigandHBondCSVFile,
    ProteinLigandHBondBlockSummaryCSVFile,
    WatpocketCSVFile,
    ProLIFContactsCSVFile,
    ContactFrequencySummaryCSVFile,
    ContactFrequencyBlockSummaryCSVFile,
    ProteinLigandSaltBridgeCSVFile,
    ProteinLigandWaterBridgeCSVFile,
    LigandRotatableBondDihedralsCSVFile,
)


@dataclass(frozen=True)
class _Observation:
    """A single long-format row before it is serialized."""

    env: str
    trial: str
    stage: str
    lambda_value: str
    metric: str
    frame: str
    time_ps: str
    value: float

    def as_row(self) -> list[str]:
        return [
            self.env,
            self.trial,
            self.stage,
            self.lambda_value,
            self.metric,
            self.frame,
            self.time_ps,
            f"{self.value:.6f}",
        ]


def _as_float(token: Any) -> Optional[float]:
    """Return ``token`` as a finite float, or ``None`` when it is not numeric."""
    if token is None:
        return None
    text = str(token).strip()
    if text == "" or text.lower() in ("nan", "none"):
        return None
    try:
        value = float(text)
    except ValueError:
        return None
    return value if math.isfinite(value) else None


def _student_t_ppf(confidence_level: float, dof: int) -> float:
    """Two-sided Student-t critical value, falling back to the normal quantile."""
    if dof < 1:
        return float("nan")
    try:
        from scipy.stats import t as student_t

        return float(student_t.ppf((1.0 + confidence_level) / 2.0, df=dof))
    except ImportError:  # pragma: no cover - scipy is an amberstudio dependency
        return 1.959963984540054


@worknodehelper(
    file_exists=True,
    input_artifact_types=_TIME_SERIES_DAT_TYPES + _CSV_TYPES,
    output_artifact_types=(ScopeTrialSummaryCSV, ScopeTrialStatsCSV),
    need_all_input_artifacts=False,
)
class ScopeTrialCollector(BaseFunnelWorkNode):
    """Roll per-trial, per-window analysis outputs into two CSVs per system.

    Parameters
    ----------
    wnid : str
        Work node identifier.
    *args
        Positional arguments forwarded to :class:`BaseFunnelWorkNode`.
    provenance : Mapping[str, Mapping[str, Any]], optional
        ``{predecessor_node_id: {"env":..., "trial":..., "stage":...,
        "lambda":...}}``.  Supplied by ``inject_analysis``; when a predecessor
        is absent from the mapping the node falls back to parsing its id.
    confidence_level : float, default 0.95
        Two-sided confidence level used for the per-(trial, metric) interval.
    **kwargs
        Keyword arguments forwarded to :class:`BaseFunnelWorkNode`.

    Raises
    ------
    ValueError
        If ``confidence_level`` is not strictly inside ``(0, 1)``.

    Notes
    -----
    ``.dat`` inputs are read as ``frame time_ps value`` series and contribute
    the artifact ``prefix`` as the metric name.  ``.csv`` inputs are only
    consumed when they carry both ``frame`` and ``time_ps`` columns: each
    additional numeric column becomes the metric ``"<prefix>:<column>"``, and a
    CSV with no numeric column at all (an event table such as contacts or
    hydrogen bonds) contributes the per-frame row count as
    ``"<prefix>:count"``.  Frame-less summary CSVs are skipped and logged;
    aggregate statistics are computed here from the long rows instead.
    """

    takes_multiple_artifacts = True
    takes_multiple_nodes = True

    def __init__(
        self,
        wnid: str,
        *args,
        provenance: Optional[Mapping[str, Mapping[str, Any]]] = None,
        confidence_level: float = 0.95,
        **kwargs,
    ) -> None:
        super().__init__(wnid=wnid, *args, **kwargs)
        if not 0.0 < confidence_level < 1.0:
            raise ValueError(f"confidence_level must be within (0, 1). Got: {confidence_level}")
        self.confidence_level = confidence_level
        self.provenance: dict[str, dict[str, Any]] = {
            node_id: dict(entry) for node_id, entry in (provenance or {}).items()
        }

    # ------------------------------------------------------------------ paths

    def _summary_path(self, sysname: str) -> Path:
        return self.work_dir / f"{ScopeTrialSummaryCSV.prefix}_{sysname}{ScopeTrialSummaryCSV.suffix}"

    def _stats_path(self, sysname: str) -> Path:
        return self.work_dir / f"{ScopeTrialStatsCSV.prefix}_{sysname}{ScopeTrialStatsCSV.suffix}"

    # ------------------------------------------------------------- provenance

    def trial_key_for(self, node_id: str) -> dict[str, str]:
        """Return the ``env``/``trial``/``stage``/``lambda`` labels for a predecessor.

        Parameters
        ----------
        node_id : str
            Identifier of the predecessor work node.

        Returns
        -------
        dict[str, str]
            All four labels, using ``""`` for anything that could not be
            determined.
        """
        entry = self.provenance.get(node_id, {})
        if entry:
            return {
                "env": str(entry.get("env", "") or ""),
                "trial": str(entry.get("trial", "") if entry.get("trial") is not None else ""),
                "stage": str(entry.get("stage", "") or ""),
                "lambda": str(entry.get("lambda", entry.get("lambda_value", "")) or ""),
            }
        return self._parse_node_id(node_id)

    @staticmethod
    def _parse_node_id(node_id: str) -> dict[str, str]:
        """Best-effort recovery of trial identity from a work node id."""
        from amberscope.injection.selectors import parse_trial_wnid

        parsed = parse_trial_wnid(node_id)
        return {
            "env": parsed[1] or "",
            "trial": "" if parsed[0] is None else str(parsed[0]),
            "stage": "",
            "lambda": "",
        }

    # ---------------------------------------------------------------- parsing

    @staticmethod
    def _read_dat_series(path: Path) -> list[tuple[str, str, float]]:
        """Parse a ``frame time_ps value`` whitespace series, ignoring ``#`` lines."""
        rows: list[tuple[str, str, float]] = []
        for raw_line in path.read_text(encoding="utf-8").splitlines():
            stripped = raw_line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            parts = stripped.split()
            if len(parts) < 3:
                continue
            value = _as_float(parts[2])
            if value is None:
                continue
            rows.append((parts[0], parts[1], value))
        return rows

    @staticmethod
    def _read_csv_rows(path: Path) -> tuple[list[str], list[dict[str, str]]]:
        with path.open(newline="", encoding="utf-8") as handle:
            reader = csv.DictReader(handle)
            header = list(reader.fieldnames or [])
            return header, [dict(row) for row in reader]

    def _observations_from_csv(
        self,
        path: Path,
        prefix: str,
        key: Mapping[str, str],
    ) -> list[_Observation]:
        header, rows = self._read_csv_rows(path)
        if not rows or not all(column in header for column in _KEY_COLUMNS):
            self.node_logger.info(
                f"{self.id} skipping '{path.name}': no per-frame ('frame', 'time_ps') columns to aggregate."
            )
            return []

        numeric_columns = [
            column
            for column in header
            if column not in _KEY_COLUMNS and any(_as_float(row.get(column)) is not None for row in rows)
        ]

        observations: list[_Observation] = []
        if numeric_columns:
            for row in rows:
                for column in numeric_columns:
                    value = _as_float(row.get(column))
                    if value is None:
                        continue
                    observations.append(
                        _Observation(
                            env=key["env"],
                            trial=key["trial"],
                            stage=key["stage"],
                            lambda_value=key["lambda"],
                            metric=f"{prefix}:{column}",
                            frame=str(row.get("frame", "")),
                            time_ps=str(row.get("time_ps", "")),
                            value=value,
                        )
                    )
            return observations

        # Event table (contacts, hbonds, bridges): collapse to a per-frame count.
        counts: dict[tuple[str, str], int] = {}
        for row in rows:
            frame_time = (str(row.get("frame", "")), str(row.get("time_ps", "")))
            counts[frame_time] = counts.get(frame_time, 0) + 1
        for (frame, time_ps), count in sorted(counts.items()):
            observations.append(
                _Observation(
                    env=key["env"],
                    trial=key["trial"],
                    stage=key["stage"],
                    lambda_value=key["lambda"],
                    metric=f"{prefix}:count",
                    frame=frame,
                    time_ps=time_ps,
                    value=float(count),
                )
            )
        return observations

    def _observations_from_artifact(self, artifact: BaseArtifact, key: Mapping[str, str]) -> list[_Observation]:
        path = Path(artifact.filepath)
        prefix = getattr(artifact, "prefix", type(artifact).__name__)
        if path.suffix == ".dat":
            return [
                _Observation(
                    env=key["env"],
                    trial=key["trial"],
                    stage=key["stage"],
                    lambda_value=key["lambda"],
                    metric=prefix,
                    frame=frame,
                    time_ps=time_ps,
                    value=value,
                )
                for frame, time_ps, value in self._read_dat_series(path)
            ]
        if path.suffix == ".csv":
            return self._observations_from_csv(path, prefix, key)
        self.node_logger.info(f"{self.id} ignoring unsupported input '{path.name}'.")
        return []

    def collect_observations(self) -> list[_Observation]:
        """Flatten every predecessor's outputs into long-format observations."""
        source_epochs = getattr(self, "_source_epochs", {}) or {}
        observations: list[_Observation] = []
        for node_id in sorted(
            self.input_artifacts.keys(),
            key=lambda nid: (source_epochs.get(nid) if source_epochs.get(nid) is not None else math.inf, nid),
        ):
            key = self.trial_key_for(node_id)
            for artifact in self.input_artifacts[node_id]:
                observations.extend(self._observations_from_artifact(artifact, key))
        return observations

    # ------------------------------------------------------------- statistics

    def build_stats_rows(self, observations: Sequence[_Observation]) -> list[list[str]]:
        """Compute per-(trial, metric) statistics plus trial-to-trial spread."""
        groups: dict[tuple[str, str, str, str, str], list[float]] = {}
        for obs in observations:
            groups.setdefault((obs.env, obs.trial, obs.stage, obs.lambda_value, obs.metric), []).append(obs.value)

        means: dict[tuple[str, str, str, str, str], float] = {}
        stats: dict[tuple[str, str, str, str, str], tuple[int, float, float, float, float, float]] = {}
        for group_key, values in groups.items():
            n = len(values)
            mean = sum(values) / n
            if n > 1:
                variance = sum((v - mean) ** 2 for v in values) / (n - 1)
                std = math.sqrt(variance)
                sem = std / math.sqrt(n)
                half_width = _student_t_ppf(self.confidence_level, n - 1) * sem
            else:
                std = 0.0
                sem = 0.0
                half_width = 0.0
            means[group_key] = mean
            stats[group_key] = (n, mean, std, sem, mean - half_width, mean + half_width)

        # Trial-to-trial spread of the per-trial means, within (env, stage, lambda, metric).
        across_trials: dict[tuple[str, str, str, str], list[float]] = {}
        for (env, _trial, stage, lambda_value, metric), mean in means.items():
            across_trials.setdefault((env, stage, lambda_value, metric), []).append(mean)

        rows: list[list[str]] = []
        for group_key in sorted(stats):
            env, trial, stage, lambda_value, metric = group_key
            n, mean, std, sem, ci_low, ci_high = stats[group_key]
            trial_means = across_trials[(env, stage, lambda_value, metric)]
            if len(trial_means) > 1:
                spread_mean = sum(trial_means) / len(trial_means)
                spread_std = math.sqrt(sum((m - spread_mean) ** 2 for m in trial_means) / (len(trial_means) - 1))
                spread_range = max(trial_means) - min(trial_means)
            else:
                spread_std = 0.0
                spread_range = 0.0
            rows.append(
                [
                    env,
                    trial,
                    stage,
                    lambda_value,
                    metric,
                    str(n),
                    f"{mean:.6f}",
                    f"{std:.6f}",
                    f"{sem:.6f}",
                    f"{ci_low:.6f}",
                    f"{ci_high:.6f}",
                    f"{spread_std:.6f}",
                    f"{spread_range:.6f}",
                ]
            )
        return rows

    # -------------------------------------------------------------------- run

    @staticmethod
    def _write_csv(path: Path, header: Iterable[str], rows: Iterable[Sequence[str]]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("w", newline="", encoding="utf-8") as handle:
            writer = csv.writer(handle)
            writer.writerow(list(header))
            writer.writerows([list(row) for row in rows])

    def _run(
        self,
        *args,
        cwd: dirpath_t,
        sysname: str,
        **kwargs,
    ) -> ArtifactContainer:
        """Aggregate every predecessor's analysis outputs for one system.

        Returns
        -------
        ArtifactContainer
            One :class:`ScopeTrialSummaryCSV` and one :class:`ScopeTrialStatsCSV`.

        Raises
        ------
        WorkNodeRunningError
            If no predecessor contributed a single usable observation.
        """
        del args, cwd, kwargs

        summary_path = self._summary_path(sysname)
        stats_path = self._stats_path(sysname)
        if self.skippable and self._try_and_skip(sysname, summary_path=summary_path, stats_path=stats_path):
            return self.output_artifacts  # type: ignore[has-type]

        observations = self.collect_observations()
        if not observations:
            err_msg = (
                f"{self.id} produced no observations for system '{sysname}'. "
                f"Predecessors: {sorted(self.input_artifacts.keys())}. "
                "The usual causes are that every predecessor analysis node failed, or that "
                "environment gating in `inject_analysis` left this leg with nothing to collect. "
                "Injected analysis nodes carry `fails_system=False` by default, so this failure "
                "is contained: `ScopeTrialReport` will still emit an empty report."
            )
            self.node_logger.error(err_msg)
            raise WorkNodeRunningError(err_msg)

        self._write_csv(summary_path, SUMMARY_HEADER, [obs.as_row() for obs in observations])
        self._write_csv(stats_path, STATS_HEADER, self.build_stats_rows(observations))
        self.node_logger.info(
            f"{self.id} wrote {len(observations)} observations for '{sysname}' to {summary_path.name}."
        )

        self.output_artifacts = self.fill_output_artifacts(sysname, summary_path=summary_path, stats_path=stats_path)
        return self.output_artifacts

    def _try_and_skip(self, sysname: str, *, summary_path: Path, stats_path: Path) -> bool:
        if not self.skippable:
            return False
        try:
            self.output_artifacts = self.fill_output_artifacts(
                sysname, summary_path=summary_path, stats_path=stats_path
            )
            self.node_logger.info(f"Skipped {self.id} WorkNode.")
            return True
        except (FileNotFoundError, ValueError) as exc:
            self.node_logger.debug(f"Can't skip {self.id}. Got: {exc}")
            return False

    def fill_output_artifacts(
        self,
        sysname: str,
        *,
        summary_path: Path,
        stats_path: Path,
    ) -> ArtifactContainer:
        for path in (summary_path, stats_path):
            if not path.exists():
                err_msg = f"Expected {self.__class__.__name__} output not found: {path}"
                self.node_logger.error(err_msg)
                raise FileNotFoundError(err_msg)
        return ArtifactContainer(sysname, [ScopeTrialSummaryCSV(summary_path), ScopeTrialStatsCSV(stats_path)])
