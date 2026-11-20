"""Embed amberscope's results in amberstudio's per-edge ``.h5`` archive.

:class:`ScopeResultsH5Payload` is a funnel over the injected analysis nodes. It picks the outputs of
one **tier**, consolidates them into a handful of members, and emits one
:class:`~amberstudio.artifacts.ResultsH5Attachment` (namespace ``"amberscope"``). Wired into the
flow's :class:`~amberstudio.worknodes.ResultsH5Archive`, that attachment lands under
``/attachments/amberscope/`` in the archive; :mod:`amberscope.analysis.archive` reads it back.

The archive is meant to be the *only* copy a consumer needs -- affinity-rxiv's Trajectory tab
renders from it instead of the S3 analysis backup -- so the default tier carries everything those
figures are drawn from, and the archive's byte budget is a guard, not a routine limit.

Tiers (:func:`results_h5_tier`) are decided from the output contract, so a new output is sorted
without touching this module:

``"trajectory"`` (the default)
    Every non-opaque output: the reductions of ``"summary"``, the per-frame RMSD series, the
    hydrogen-bond and bridge event tables, the per-frame torsion angles, the long trial summary, the
    ProLIF contact table, and the replica-exchange tables (acceptance matrix, occupancy, walker
    drift, ...). Also the RDKit torsion depictions and the ProLIF interaction-network HTML, which
    have no tabular source to redraw them from. It grows with frames x trials.
``"summary"``
    Plain-CSV ``reduction`` tables (trial statistics, block summaries, RMSF, contact frequencies, the
    per-window replica-exchange reductions), the replica-exchange summary JSON and every manifest.
    Its size follows legs x trials x states x metrics, never frames.
never
    The rendered per-trial and REM reports (HTML; the ProLIF network HTML above is the one HTML
    output that *is* embedded), PNG plots (the contact barcode is redrawn from the ProLIF table),
    PDB, and the two exchange-scaled replica-exchange tables no figure reads
    (``scope-rem-diffusion``, which alone is several MiB per trial, and ``scope-rem-walker-trajectory``).

Consolidation keeps the member count (and HDF5's per-variable overhead) small: every plain-CSV
input of one artifact class becomes one table with two leading columns, ``source_node`` and
``source_file``; every other input of one class becomes one JSON list of
``{"source_node", "source_file", "content"}`` records (``content`` parsed for JSON files, text
otherwise); and all manifests become one ``scope-manifest`` JSON list. A file byte-identical to one
already taken (every chain over one molecule writes the same torsion depictions) is stored once and
listed in ``scope-duplicates`` as ``{"source_node", "source_file", "same_as_node", "same_as_file"}``.

The event tables cannot be counted without a frame-dense series of the same trial (a frame with no
event has no row), so their members share the ``frame-axis`` member group with the per-frame
binding-site RMSD and watpocket members: the archive's budget keeps or drops them together.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
from collections.abc import Mapping
from importlib import metadata
from pathlib import Path
from typing import Any, ClassVar, Literal, Optional

from amberstudio.artifacts import (
    ArtifactContainer,
    BaseArtifact,
    BindingSiteRMSDDataFile,
    ProteinLigandHBondCSVFile,
    ResultsH5Attachment,
)
from amberstudio.primitives import dirpath_t
from amberstudio.worknodes import BaseFunnelWorkNode, worknodehelper
from amberstudio.worknodes.analysis.resultsh5 import ResultsH5AttachmentMember, write_results_h5_attachment

from amberscope.analysis.manifest import MANIFEST_VERSION
from amberscope.analysis.schema import (
    DIALECT_CSV,
    ROW_SCOPE_OPAQUE,
    ROW_SCOPE_REDUCTION,
    schema_for,
)
from amberscope.artifacts.analysis import (
    LigandRotatableBondDihedralDiagramsCSVFile,
    ProLIFLigNetworkHTML,
    ProteinLigandSaltBridgeCSVFile,
    ProteinLigandWaterBridgeCSVFile,
    ScopeAnalysisManifestJSON,
    ScopeREMDiffusionCSV,
    ScopeREMExchangeAcceptanceCSV,
    ScopeREMOccupancyCSV,
    ScopeREMSummaryJSON,
    ScopeREMWalkerDriftCSV,
    ScopeREMWalkerTrajectoryCSV,
    WatpocketCSVFile,
)

__all__ = (
    "RESULTS_H5_DEFAULT_TIER",
    "RESULTS_H5_FRAME_AXIS_GROUP",
    "RESULTS_H5_NAMESPACE",
    "RESULTS_H5_TIERS",
    "ScopeResultsH5Payload",
    "results_h5_tier",
    "sibling_manifests",
)

#: The ``/attachments/<namespace>`` group amberscope writes.
RESULTS_H5_NAMESPACE = "amberscope"
#: Tiers a payload can be built at, smallest first.
RESULTS_H5_TIERS: tuple[str, ...] = ("summary", "trajectory")
#: What ``inject_analysis`` embeds unless told otherwise.
RESULTS_H5_DEFAULT_TIER = "trajectory"
#: Member group binding the event tables to the frame-dense series their counts are built on.
RESULTS_H5_FRAME_AXIS_GROUP = "frame-axis"

ResultsH5Tier = Literal["summary", "trajectory"]

#: ``reduction`` tables whose size follows the sampling (exchange attempts) or the window count
#: squared, not the trial count: trajectory tier, not summary.
_SAMPLING_SCALED: tuple[type, ...] = (
    ScopeREMDiffusionCSV,
    ScopeREMExchangeAcceptanceCSV,
    ScopeREMOccupancyCSV,
    ScopeREMWalkerDriftCSV,
)
#: Tables no consumer draws from and too large to carry anyway: never embedded.
_NEVER: tuple[type, ...] = (ScopeREMDiffusionCSV, ScopeREMWalkerTrajectoryCSV)
#: Opaque (or opaque-carrying) outputs with nothing to redraw them from: trajectory tier.
_TRAJECTORY_OPAQUE: tuple[type, ...] = (LigandRotatableBondDihedralDiagramsCSVFile, ProLIFLigNetworkHTML)
#: Opaque outputs small enough, and structural enough, for the summary tier.
_SUMMARY_OPAQUE: tuple[type, ...] = (ScopeREMSummaryJSON, ScopeAnalysisManifestJSON)
#: Event tables, and the frame-dense series their per-frame counts are densified on.
_FRAME_AXIS: tuple[type, ...] = (
    ProteinLigandHBondCSVFile,
    ProteinLigandSaltBridgeCSVFile,
    ProteinLigandWaterBridgeCSVFile,
    BindingSiteRMSDDataFile,
    WatpocketCSVFile,
)

_CSV_MEDIA_TYPE = "text/csv"
_JSON_MEDIA_TYPE = "application/json"
_MANIFEST_MEMBER = "scope-manifest"
_DUPLICATES_MEMBER = "scope-duplicates"


def results_h5_tier(artifact: object) -> Optional[str]:
    """Return the smallest tier an output belongs to: ``"summary"``, ``"trajectory"``, or ``None`` (never).

    Parameters
    ----------
    artifact : object
        An artifact instance or class. One with no declared schema is never embedded (and the gap
        is the contract test's to catch, not this function's).
    """
    artifact_type = artifact if isinstance(artifact, type) else type(artifact)
    if issubclass(artifact_type, _NEVER):
        return None
    if issubclass(artifact_type, _TRAJECTORY_OPAQUE):
        return "trajectory"
    if issubclass(artifact_type, _SUMMARY_OPAQUE):
        return "summary"
    if issubclass(artifact_type, _SAMPLING_SCALED):
        return "trajectory"
    schema = schema_for(artifact_type)
    if schema is None or schema.row_scope == ROW_SCOPE_OPAQUE:
        return None
    if schema.row_scope == ROW_SCOPE_REDUCTION and schema.dialect == DIALECT_CSV:
        return "summary"
    return "trajectory"


def _in_tier(artifact: object, tier: str) -> bool:
    found = results_h5_tier(artifact)
    return found is not None and RESULTS_H5_TIERS.index(found) <= RESULTS_H5_TIERS.index(tier)


def sibling_manifests(paths: list[tuple[str, Path]]) -> list[tuple[str, Path]]:
    """Return ``(node_id, path)`` of the ``scope-manifest_*.json`` files beside each collected path.

    Manifests are deliberately not output artifacts (see
    :meth:`~amberscope.worknodes.s3analysis.BaseScopeS3AnalysisBackup._sibling_manifests`), so a
    consumer picks them up from disk next to the files it already has. One scan per directory.
    """
    seen: set[Path] = set()
    found: list[tuple[str, Path]] = []
    for node_id, filepath in paths:
        directory = filepath.parent
        if directory in seen:
            continue
        seen.add(directory)
        pattern = f"{ScopeAnalysisManifestJSON.prefix}_*{ScopeAnalysisManifestJSON.suffix}"
        found.extend((node_id, manifest) for manifest in sorted(directory.glob(pattern)) if manifest.is_file())
    return found


def _amberscope_version() -> str:
    try:
        return metadata.version("amberscope")
    except metadata.PackageNotFoundError:
        return "unknown"


@worknodehelper(
    file_exists=True,
    input_artifact_types=(BaseArtifact,),
    output_artifact_types=(ResultsH5Attachment,),
    need_all_input_artifacts=False,
)
class ScopeResultsH5Payload(BaseFunnelWorkNode):
    """Pick one tier of analysis outputs and emit them as a ``ResultsH5Attachment`` for the archive.

    Parameters
    ----------
    wnid : str
        Work node identifier.
    *args
        Forwarded to :class:`BaseFunnelWorkNode`.
    tier : {"trajectory", "summary"}, default "trajectory"
        Which outputs to embed; see the module docstring.
    attrs : Mapping[str, Any], optional
        Extra group attributes (``inject_analysis`` passes the spec's factory names and the
        sliced states). JSON-serialisable values.
    **kwargs
        Forwarded to :class:`BaseFunnelWorkNode`.

    Notes
    -----
    It never fails for want of inputs: a predecessor that failed is simply absent from its inputs,
    and with nothing in the tier it still emits an attachment with no members, so the archive
    records that amberscope ran. The output is byte-deterministic for the same inputs, which keeps
    the archive's ``content_sha256`` skip stable across reruns. It always rebuilds: it is cheap.
    """

    takes_multiple_artifacts = True
    takes_multiple_nodes = True
    #: The ``/attachments`` group name.
    namespace: ClassVar[str] = RESULTS_H5_NAMESPACE

    def __init__(
        self,
        wnid: str,
        *args,
        tier: ResultsH5Tier = "trajectory",
        attrs: Optional[Mapping[str, Any]] = None,
        **kwargs,
    ) -> None:
        super().__init__(wnid=wnid, *args, **kwargs)
        if tier not in RESULTS_H5_TIERS:
            raise ValueError(f"`tier` must be one of {RESULTS_H5_TIERS}, got {tier!r}.")
        self.tier: str = tier
        self.attrs: dict[str, Any] = dict(attrs or {})

    # ------------------------------------------------------------------ inputs
    def _inputs(self) -> list[tuple[str, Path, BaseArtifact]]:
        """``(node_id, path, artifact)`` of every file input, sorted by node id then path, deduplicated."""
        found: dict[Path, tuple[str, Path, BaseArtifact]] = {}
        for node_id, container in (self.input_artifacts or {}).items():
            for artifact in container:
                filepath = getattr(artifact, "filepath", None)
                if filepath is None or not Path(filepath).is_file():
                    continue
                path = Path(filepath)
                found.setdefault(path.resolve(), (str(node_id), path, artifact))
        return sorted(found.values(), key=lambda item: (item[0], item[1].name))

    # -------------------------------------------------------------- members
    @staticmethod
    def _json_record(node_id: str, path: Path) -> dict[str, Any]:
        text = path.read_text(encoding="utf-8")
        content: Any = text
        if path.suffix == ".json":
            try:
                content = json.loads(text)
            except json.JSONDecodeError:
                pass
        return {"source_node": node_id, "source_file": path.name, "content": content}

    def _build_members(self, out_dir: Path) -> tuple[list[ResultsH5AttachmentMember], int, int]:
        """Write the consolidated member files into ``out_dir``; return them, the files used and those left out."""
        inputs = self._inputs()
        selected = [(node_id, path, art) for node_id, path, art in inputs if _in_tier(art, self.tier)]
        n_left_out = len(inputs) - len(selected)

        # Byte-identical files are stored once; the rest are recorded so extraction restores them.
        first_by_digest: dict[str, tuple[str, str]] = {}
        duplicates: list[dict[str, str]] = []
        unique: list[tuple[str, Path, BaseArtifact]] = []
        for node_id, path, artifact in selected:
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            if digest in first_by_digest:
                same_node, same_file = first_by_digest[digest]
                duplicates.append(
                    {
                        "source_node": node_id,
                        "source_file": path.name,
                        "same_as_node": same_node,
                        "same_as_file": same_file,
                    }
                )
                continue
            first_by_digest[digest] = (node_id, path.name)
            unique.append((node_id, path, artifact))

        # Group by artifact class prefix; a plain-CSV class with two different headers splits.
        csv_groups: dict[tuple[str, tuple[str, ...]], list[tuple[str, Path, list[list[str]]]]] = {}
        json_groups: dict[str, list[dict[str, Any]]] = {}
        frame_axis: set[str] = set()
        for node_id, path, artifact in unique:
            prefix = str(getattr(type(artifact), "prefix", "") or type(artifact).__name__)
            if isinstance(artifact, _FRAME_AXIS):
                frame_axis.add(prefix)
            schema = schema_for(artifact)
            if schema is not None and schema.dialect == DIALECT_CSV and path.suffix == ".csv":
                rows = list(csv.reader(io.StringIO(path.read_text(encoding="utf-8"))))
                if not rows:
                    continue
                csv_groups.setdefault((prefix, tuple(rows[0])), []).append((node_id, path, rows[1:]))
            else:
                json_groups.setdefault(prefix, []).append(self._json_record(node_id, path))

        manifests = [
            self._json_record(node_id, path)
            for node_id, path in sibling_manifests([(node_id, path) for node_id, path, _ in inputs])
        ]

        members: list[ResultsH5AttachmentMember] = []
        used_names: set[str] = set()

        def _name(base: str) -> str:
            name, n = base, 2
            while name in used_names:
                name, n = f"{base}.{n}", n + 1
            used_names.add(name)
            return name

        def _group(prefix: str) -> Optional[str]:
            return RESULTS_H5_FRAME_AXIS_GROUP if prefix in frame_axis else None

        for (prefix, header), sources in sorted(csv_groups.items()):
            name = _name(prefix)
            target = out_dir / f"{name}.csv"
            buffer = io.StringIO()
            writer = csv.writer(buffer, lineterminator="\n")
            writer.writerow(["source_node", "source_file", *header])
            for node_id, path, rows in sources:
                writer.writerows([node_id, path.name, *row] for row in rows)
            target.write_text(buffer.getvalue(), encoding="utf-8")
            members.append(ResultsH5AttachmentMember(name, target, _CSV_MEDIA_TYPE, group=_group(prefix)))
        for prefix, records in sorted(json_groups.items()):
            name = _name(prefix)
            target = out_dir / f"{name}.json"
            target.write_text(json.dumps(records, indent=1, sort_keys=True) + "\n", encoding="utf-8")
            members.append(ResultsH5AttachmentMember(name, target, _JSON_MEDIA_TYPE, group=_group(prefix)))
        if manifests:
            name = _name(_MANIFEST_MEMBER)
            target = out_dir / f"{name}.json"
            target.write_text(json.dumps(manifests, indent=1, sort_keys=True) + "\n", encoding="utf-8")
            members.append(ResultsH5AttachmentMember(name, target, _JSON_MEDIA_TYPE))
        if duplicates:
            name = _name(_DUPLICATES_MEMBER)
            target = out_dir / f"{name}.json"
            target.write_text(json.dumps(duplicates, indent=1, sort_keys=True) + "\n", encoding="utf-8")
            members.append(ResultsH5AttachmentMember(name, target, _JSON_MEDIA_TYPE))
        return members, len(selected) + len(manifests), n_left_out

    # -------------------------------------------------------------------- run
    def _members_dir(self, sysname: str) -> Path:
        return Path(self.work_dir) / f"results-h5-members_{sysname}"

    def _run(self, *args, cwd: dirpath_t, sysname: str, **kwargs) -> ArtifactContainer:
        """Build the members and the attachment index for one system."""
        del args, cwd, kwargs
        out_dir = self._members_dir(sysname)
        if out_dir.exists():
            for stale in out_dir.iterdir():
                if stale.is_file():
                    stale.unlink()
        out_dir.mkdir(parents=True, exist_ok=True)
        members, n_used, n_left_out = self._build_members(out_dir)
        attrs = {
            **self.attrs,
            "tier": self.tier,
            "sysname": sysname,
            "amberscope_version": _amberscope_version(),
            "manifest_version": MANIFEST_VERSION,
            "n_source_files": n_used,
            "n_left_out": n_left_out,
        }
        index = write_results_h5_attachment(out_dir, self.namespace, members, attrs)
        self.node_logger.info(
            f"{self.id}: {len(members)} member(s) from {n_used} file(s) at tier '{self.tier}' for '{sysname}' "
            f"({n_left_out} input file(s) outside the tier)."
        )
        self.output_artifacts = ArtifactContainer(sysname, [ResultsH5Attachment(index)])
        return self.output_artifacts

    def _try_and_skip(self, sysname: str) -> bool:
        """Never skip: rebuilding is cheap and keeps the attachment current with its inputs."""
        del sysname
        return False

    def fill_output_artifacts(self, sysname: str) -> ArtifactContainer:
        """Re-emit an existing attachment index of ``sysname``."""
        index = (
            self._members_dir(sysname) / f"{ResultsH5Attachment.prefix}_{self.namespace}{ResultsH5Attachment.suffix}"
        )
        if not index.is_file():
            raise FileNotFoundError(f"No results-h5 attachment for system '{sysname}' at {index}.")
        return ArtifactContainer(sysname, [ResultsH5Attachment(index)])
