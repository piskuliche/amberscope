"""The public, artifact-agnostic reader for everything amberscope writes.

Before this module, opening an analysis output meant knowing which producer
wrote it: an RMSD ``.dat`` needed ``sep=r"\\s+"`` and a hand-supplied column
list, a ProLIF contacts CSV needed ``header=[0, 1, 2, 3]``, an H-bond CSV was a
plain ``read_csv`` whose rows were *events* rather than frames, and turning any
of them into a comparable timeseries was left to each caller.  Three callers
existed and all three did it differently -- which is how
``ScopeTrialCollector`` and ``AnalysisHTMLReport`` ended up disagreeing about
whether a frame with no H-bond contributes ``0`` or contributes nothing.

This module has exactly one job: **make the caller's code identical regardless
of which producer wrote the file.**  It dispatches on the artifact's declared
:class:`~amberscope.analysis.schema.AnalysisSchema` -- never on the filename
suffix -- and it never raises for a file that is missing, empty or unreadable;
it returns ``None``, which is the convention already established by
:func:`amberscope.analysis.frames.read_frame_source` and ``report._read_csv``.

The four entry points
---------------------

:func:`discover`
    Resolve a directory of outputs to ``(path, artifact class, schema)`` triples.
:func:`read_table`
    The file as it is on disk, correctly parsed for its dialect.
:func:`read_series`
    **The canonical timeseries.**  Always ``frame | time_ps | metric | value``,
    always the same dtypes, whatever the producer.
:func:`read_detail`
    A magnitude column reduced onto the frame axis, gaps left ``NaN``.

Counts densify, magnitudes do not
---------------------------------

:func:`read_series` on an :data:`~amberscope.analysis.schema.ROW_SCOPE_EVENT`
output routes through :func:`amberscope.analysis.frames.densify_counts`, so a
frame in which no event occurred contributes ``0`` rather than vanishing from
the series (invariant 10).  :func:`read_detail` routes through
:func:`~amberscope.analysis.frames.densify_values`, which leaves those same
frames ``NaN``: a frame with no H-bond has no H-bond distance, it does not have
a distance of zero (invariant 11).  No densification logic is written here --
duplicating those primitives is precisely what this module exists to delete.

Which unit reaches ``attrs``
----------------------------

:class:`~amberscope.analysis.schema.Column` units are drawn from the closed
:data:`~amberscope.analysis.schema.UNIT_VOCABULARY` (``"angstrom"``), while the
older :class:`~amberscope.analysis.schema.Metric.unit` still carries display
text (``"Å"``).  The loader surfaces the **Column** unit whenever the value
column is declared, falling back to the metric's unit only when it is not (a
``count`` metric has no source column at all).  A plotting layer can therefore
switch on the unit it receives, which is the whole reason the vocabulary is
closed.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterator, Optional, Union

import pandas as pd

from amberstudio.artifacts import ArtifactRegistry

from .frames import FRAME_COLUMNS, densify_counts, densify_values, frame_index, union_frame_index
from .schema import (
    DIALECT_OPAQUE,
    DIALECT_PROLIF_WIDE,
    DIALECT_WHITESPACE_DAT,
    DIALECT_WIDE_MATRIX,
    PER_FRAME_COUNT,
    ROLE_METRIC,
    ROW_SCOPE_EVENT,
    ROW_SCOPE_FRAME,
    AnalysisSchema,
    Column,
    Metric,
    analysis_label_for,
    labeled_prefix,
    metric_name,
    schema_for,
)

__all__ = (
    "MANIFEST_GLOB",
    "OutputRef",
    "SERIES_COLUMNS",
    "discover",
    "read_detail",
    "read_directory",
    "read_series",
    "read_table",
    "ref_for",
)

logger = logging.getLogger(__name__)

#: The column contract of :func:`read_series`, in order.  Identical for every
#: artifact, which is the entire point of this module.
SERIES_COLUMNS: tuple[str, ...] = ("frame", "time_ps", "metric", "value")

#: Filename pattern of the scope manifest, when one is present.  Reading it is an
#: optimization over filename resolution, never a requirement.
MANIFEST_GLOB = "scope-manifest_*.json"

#: Keys a manifest may hang its record list off.  Tolerated liberally because a
#: manifest that cannot be parsed must degrade to filename resolution, not fail.
_MANIFEST_LIST_KEYS: tuple[str, ...] = ("outputs", "entries", "artifacts", "files", "records")
_MANIFEST_PATH_KEYS: tuple[str, ...] = ("path", "filepath", "file", "filename", "name")
_MANIFEST_TYPE_KEYS: tuple[str, ...] = ("artifact", "artifact_type", "artifact_class", "type", "class")

#: Fallback column names for a whitespace ``.dat`` whose schema declares none.
_DAT_FALLBACK_COLUMNS: tuple[str, ...] = FRAME_COLUMNS + ("value",)


@dataclass(frozen=True)
class OutputRef:
    """One analysis output on disk, resolved to its class and its schema.

    Parameters
    ----------
    path : Path
        Absolute or relative path to the file.
    artifact_type : type
        The artifact class the filename resolved to.
    schema : AnalysisSchema
        Its declared schema.  An output whose class carries no schema is never
        turned into an ``OutputRef`` -- :func:`discover` skips it and logs at
        debug -- so this is never ``None``.

    Examples
    --------
    >>> ref = OutputRef(Path("ligand-rmsd_sys.dat"), LigandRMSDDataFile, schema)
    >>> ref.prefix
    'ligand-rmsd'
    >>> OutputRef(Path("ligand-rmsd@lig1.dat"), LigandRMSDDataFile, schema).prefix
    'ligand-rmsd@lig1'
    """

    path: Path
    artifact_type: type
    schema: AnalysisSchema

    @property
    def base_prefix(self) -> str:
        """The artifact **class**'s filename prefix, with no per-instance label."""
        return str(getattr(self.artifact_type, "prefix", self.artifact_type.__name__))

    @property
    def label(self) -> str:
        """The per-instance analysis label this file carries, or ``""``."""
        return analysis_label_for(self.path, self.base_prefix)

    @property
    def prefix(self) -> str:
        """The name under which this file's metrics are published.

        Labeled when the filename carries a label, so two sibling nodes -- the two
        ligands of a dual-topology edge -- publish distinct metrics instead of one
        pooled series.  Everything downstream (``read_series``, ``read_directory``,
        ``_select_metric``) names metrics off this property, so this is the only
        place the label has to be applied.
        """
        return labeled_prefix(self.base_prefix, self.label)

    def __str__(self) -> str:
        return f"{self.artifact_type.__name__}({self.path.name})"


# --------------------------------------------------------------------- resolve


def _resolve_artifact_type(path: Path) -> Optional[type]:
    """Return the artifact class ``path``'s filename resolves to, or ``None``.

    Uses the established idiom (see ``worknodes/watpocket.py:361``):
    :meth:`ArtifactRegistry.create_instance_by_filename` first, falling back to
    :meth:`ArtifactRegistry.candidate_artifacts_by_filename` when the name is
    ambiguous -- in which case a candidate that carries a declared schema wins
    over one that does not.
    """
    try:
        return type(ArtifactRegistry.create_instance_by_filename(path))
    except Exception as exc:  # noqa: BLE001 - the registry raises several unrelated types
        logger.debug(f"No unique artifact for '{path.name}': {exc}. Trying candidates.")
    try:
        candidates = ArtifactRegistry.candidate_artifacts_by_filename(path)
    except Exception as exc:  # noqa: BLE001
        logger.debug(f"No candidate artifact for '{path.name}': {exc}.")
        return None
    for candidate in candidates:
        if schema_for(candidate) is not None:
            return candidate
    return candidates[0] if candidates else None


def _iter_manifest_records(payload: Any) -> Iterator[dict]:
    """Yield the record mappings of a manifest payload, whatever shape it has."""
    if isinstance(payload, list):
        for item in payload:
            if isinstance(item, dict):
                yield item
        return
    if not isinstance(payload, dict):
        return
    for key in _MANIFEST_LIST_KEYS:
        value = payload.get(key)
        if isinstance(value, list):
            for item in value:
                if isinstance(item, dict):
                    yield item
        elif isinstance(value, dict):
            for name, item in value.items():
                if isinstance(item, dict):
                    yield {**item, "__key__": name}


def _manifest_types(directory: Path) -> dict[str, type]:
    """Return ``{filename: artifact class}`` merged over every manifest present.

    Every ``scope-manifest_*.json`` in ``directory`` is read and merged.  A
    manifest that is missing, malformed, or names a class the registry does not
    know contributes nothing and is logged at debug: it is an optimization over
    filename resolution, never a requirement.
    """
    resolved: dict[str, type] = {}
    for manifest_path in sorted(directory.glob(MANIFEST_GLOB)):
        try:
            payload = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            logger.debug(f"Ignoring unreadable manifest '{manifest_path.name}': {exc}.")
            continue
        for record in _iter_manifest_records(payload):
            name = next(
                (str(record[key]) for key in _MANIFEST_PATH_KEYS if record.get(key)),
                record.get("__key__"),
            )
            type_name = next((str(record[key]) for key in _MANIFEST_TYPE_KEYS if record.get(key)), None)
            if not name or not type_name:
                continue
            try:
                artifact_type = ArtifactRegistry.get_artifact_by_name(type_name)
            except Exception as exc:  # noqa: BLE001
                logger.debug(f"Manifest '{manifest_path.name}' names unknown artifact '{type_name}': {exc}.")
                continue
            resolved[Path(name).name] = artifact_type
    return resolved


def discover(directory: Union[str, Path]) -> list[OutputRef]:
    """Resolve every analysis output in ``directory`` to its class and schema.

    Parameters
    ----------
    directory : str or Path
        A work directory, a pipeline output tree, or anything else holding
        analysis files.  Walked recursively.

    Returns
    -------
    list of OutputRef
        Sorted by path, so the result is stable across runs.  Files that resolve
        to no artifact, or to an artifact with no declared schema, are skipped
        and logged at debug -- a directory of Amber inputs is not an error.

    Notes
    -----
    A ``scope-manifest_*.json`` written beside the outputs is preferred when
    present, because it records the class the producer actually emitted rather
    than the one a filename happens to resolve to.  It is strictly an
    optimization: an absent or unparseable manifest degrades to filename
    resolution and yields the same refs.
    """
    root = Path(directory)
    if not root.is_dir():
        logger.debug(f"discover: '{root}' is not a directory.")
        return []

    declared = _manifest_types(root)
    refs: list[OutputRef] = []
    for path in sorted(p for p in root.rglob("*") if p.is_file()):
        if path.name.startswith("scope-manifest_") and path.suffix == ".json":
            continue
        artifact_type = declared.get(path.name) or _resolve_artifact_type(path)
        if artifact_type is None:
            logger.debug(f"discover: no artifact class for '{path.name}'; skipping.")
            continue
        schema = schema_for(artifact_type)
        if schema is None:
            logger.debug(f"discover: '{artifact_type.__name__}' has no declared schema; skipping '{path.name}'.")
            continue
        refs.append(OutputRef(path=path, artifact_type=artifact_type, schema=schema))
    return refs


def ref_for(source: Union[str, Path, OutputRef]) -> Optional[OutputRef]:
    """Normalize a path or an :class:`OutputRef` to an :class:`OutputRef`.

    Public because :mod:`amberscope.analysis.plot` needs it too, and a second
    filename-to-artifact resolver is exactly the drift the output contract
    exists to remove: this one goes through
    ``ArtifactRegistry.create_instance_by_filename`` with a candidate fallback,
    so anything that re-derives it by prefix matching will disagree at the edges.

    Returns
    -------
    OutputRef or None
        ``None`` when the file resolves to no artifact class, or to one with no
        declared schema. Callers treat that as "not a described analysis
        output", not as an error.
    """
    if isinstance(source, OutputRef):
        return source
    path = Path(source)
    artifact_type = _resolve_artifact_type(path)
    if artifact_type is None:
        logger.debug(f"No artifact class for '{path.name}'.")
        return None
    schema = schema_for(artifact_type)
    if schema is None:
        logger.debug(f"'{artifact_type.__name__}' has no declared schema.")
        return None
    return OutputRef(path=path, artifact_type=artifact_type, schema=schema)


# ----------------------------------------------------------------- read_table


def _dat_column_names(schema: AnalysisSchema) -> list[str]:
    """Column names for a headerless ``.dat``, taken from the declared schema."""
    names = [column.name for column in schema.columns]
    return names or list(_DAT_FALLBACK_COLUMNS)


def _stamp_table_attrs(dataframe: pd.DataFrame, artifact_type: type, schema: AnalysisSchema) -> None:
    """Attach the schema's identity, units and labels to ``dataframe.attrs``."""
    units: dict[str, str] = {}
    labels: dict[str, str] = {}
    if not isinstance(dataframe.columns, pd.MultiIndex):
        present = set(dataframe.columns)
        for column in schema.columns:
            if column.name in present:
                units[column.name] = column.unit
                labels[column.name] = column.label
    dataframe.attrs.update(
        {
            "artifact": artifact_type.__name__,
            "row_scope": schema.row_scope,
            "dialect": schema.dialect,
            "units": units,
            "labels": labels,
        }
    )


def read_table(path: Union[str, Path], artifact: Optional[object] = None) -> Optional[pd.DataFrame]:
    """Read one analysis output exactly as its dialect requires.

    Parameters
    ----------
    path : str or Path
        The file to read.
    artifact : object, optional
        An artifact instance or class stating what the file is.  When ``None``
        (the default) the class is resolved from the filename.

    Returns
    -------
    pandas.DataFrame or None
        ``None`` for a missing, empty, unreadable or unresolvable file, and for
        a :data:`~amberscope.analysis.schema.DIALECT_OPAQUE` artifact (a PNG, an
        HTML report, a PDB) -- which is declared, not unknown.  This function
        never raises for a bad file.

    Notes
    -----
    Dispatch is on ``schema.dialect``, never on the filename suffix.  A
    :data:`~amberscope.analysis.schema.DIALECT_PROLIF_WIDE` table comes back with
    its four-level ``MultiIndex`` header intact, so ``df.attrs["units"]`` is
    empty for it -- no flat column name survives that parse.
    """
    file_path = Path(path)
    if artifact is None:
        ref = ref_for(file_path)
        if ref is None:
            return None
        artifact_type, schema = ref.artifact_type, ref.schema
    else:
        artifact_type = artifact if isinstance(artifact, type) else type(artifact)
        resolved = schema_for(artifact_type)
        if resolved is None:
            logger.debug(f"'{artifact_type.__name__}' has no declared schema; cannot read '{file_path.name}'.")
            return None
        schema = resolved

    if schema.dialect == DIALECT_OPAQUE:
        logger.info(
            f"'{file_path.name}' is declared opaque (content type "
            f"'{schema.content_type or 'unknown'}'); it is not tabular and has no dataframe."
        )
        return None
    if not file_path.exists():
        logger.debug(f"'{file_path}' does not exist.")
        return None

    try:
        if schema.dialect == DIALECT_WHITESPACE_DAT:
            dataframe = pd.read_csv(file_path, comment="#", sep=r"\s+", names=_dat_column_names(schema))
        elif schema.dialect == DIALECT_PROLIF_WIDE:
            dataframe = pd.read_csv(file_path, header=[0, 1, 2, 3], index_col=0)
        elif schema.dialect == DIALECT_WIDE_MATRIX:
            # One header row and a leading index column. Distinct from the ProLIF branch
            # above, which hardcodes four header levels: reading a single-header matrix that
            # way does NOT raise -- it succeeds and consumes the leading data rows as extra
            # header levels, returning a MultiIndex frame of nonsense with rows missing. So
            # the hazard is silently wrong data reaching a caller, not a `None` it can
            # check for, which is why this needs its own dialect rather than a fallback.
            dataframe = pd.read_csv(file_path, header=0, index_col=0)
        else:
            dataframe = pd.read_csv(file_path)
    except (OSError, ValueError, pd.errors.ParserError) as exc:
        logger.debug(f"Could not parse '{file_path.name}' as dialect '{schema.dialect}': {exc}.")
        return None
    if dataframe.empty:
        logger.debug(f"'{file_path.name}' parsed to an empty table.")
        return None

    _stamp_table_attrs(dataframe, artifact_type, schema)
    return dataframe


# ---------------------------------------------------------------- read_series


def _select_metric(schema: AnalysisSchema, prefix: str, metric: Optional[str]) -> Optional[Metric]:
    """Pick the requested metric, defaulting to the artifact's primary one."""
    if not schema.metrics:
        return None
    if metric is None:
        return schema.metrics[0]
    for declared in schema.metrics:
        if metric in (declared.name, metric_name(prefix, declared)):
            return declared
    return None


def _value_column(schema: AnalysisSchema, metric: Metric) -> Optional[str]:
    """Return the source column ``metric`` reads, resolving ``.dat``'s implicit one."""
    if metric.column is not None:
        return metric.column
    if schema.dialect == DIALECT_WHITESPACE_DAT:
        declared = [column.name for column in schema.columns if column.role == ROLE_METRIC]
        return declared[0] if declared else _DAT_FALLBACK_COLUMNS[-1]
    return None


def _unit_and_label(schema: AnalysisSchema, metric: Metric, column_name: Optional[str]) -> tuple[str, str]:
    """Return the unit and label to publish, preferring the declared column's.

    ``Column.unit`` is drawn from the closed :data:`UNIT_VOCABULARY`;
    ``Metric.unit`` still carries display text.  The column wins where it
    exists, so consumers see one vocabulary.
    """
    declared: Optional[Column] = schema.column(column_name) if column_name else None
    if declared is not None:
        return declared.unit or metric.unit, declared.label or metric.label
    return metric.unit, metric.label


def _as_series(dense: pd.DataFrame, value_column: str, name: str) -> pd.DataFrame:
    """Coerce a dense ``frame``/``time_ps``/``value_column`` table to the contract."""
    series = pd.DataFrame(
        {
            "frame": pd.to_numeric(dense["frame"], errors="coerce").astype("int64"),
            "time_ps": pd.to_numeric(dense["time_ps"], errors="coerce").astype("float64"),
            "metric": pd.Series([name] * len(dense), dtype="object"),
            "value": pd.to_numeric(dense[value_column], errors="coerce").astype("float64"),
        }
    )
    return series.sort_values(list(FRAME_COLUMNS)).reset_index(drop=True)


def read_series(
    source: Union[str, Path, OutputRef],
    *,
    metric: Optional[str] = None,
    index: Optional[pd.DataFrame] = None,
) -> Optional[pd.DataFrame]:
    """Return one analysis output as the canonical ``frame|time_ps|metric|value``.

    This is the function the output contract exists to provide.  An RMSD
    ``.dat``, a frame-dense watpocket CSV and a sparse H-bond event table all
    come back with the *same four columns in the same order with the same
    dtypes*, so a caller can concatenate or plot them without knowing which
    producer wrote which.

    Parameters
    ----------
    source : str or Path or OutputRef
        The output to read.
    metric : str, optional
        Which declared metric to return, by its
        :attr:`~amberscope.analysis.schema.Metric.name` or by its full
        :func:`~amberscope.analysis.schema.metric_name`.  Defaults to the
        artifact's primary metric.
    index : pandas.DataFrame, optional
        The trial's frame axis, from
        :func:`amberscope.analysis.frames.frame_index`.  **Supply it for event
        tables**: it is what makes a frame with no event contribute ``0``.  When
        omitted, an event table's axis is inferred from its own rows and a
        warning is logged, because trailing frames in which nothing happened
        cannot be recovered that way.

    Returns
    -------
    pandas.DataFrame or None
        Columns ``frame`` (``int64``), ``time_ps`` (``float64``), ``metric``
        (``object``), ``value`` (``float64``), sorted by frame.  ``attrs``
        carries ``metric``, ``unit``, ``label``, ``artifact`` and ``row_scope``.

        ``None`` for a reduction or an opaque artifact -- both are *declared*
        and deliberately contribute no timeseries, which is logged at INFO -- and
        for a file that could not be read.

    Examples
    --------
    >>> rmsd = read_series("ligand-rmsd_sys.dat")
    >>> hbonds = read_series("protein-ligand-hbonds_sys.csv", index=frame_index(rmsd))
    >>> list(rmsd.columns) == list(hbonds.columns)
    True
    """
    ref = ref_for(source)
    if ref is None:
        return None
    schema = ref.schema

    if schema.row_scope not in (ROW_SCOPE_FRAME, ROW_SCOPE_EVENT):
        logger.info(
            f"'{ref.path.name}' ({ref.artifact_type.__name__}) is declared "
            f"'{schema.row_scope}'; it carries no frame axis and deliberately contributes "
            "no series. Use read_table() for its contents."
        )
        return None

    selected = _select_metric(schema, ref.prefix, metric)
    if selected is None:
        logger.info(
            f"'{ref.path.name}' ({ref.artifact_type.__name__}) declares no metric"
            f"{'' if metric is None else f' called {metric!r}'}; nothing to return as a series."
        )
        return None

    table = read_table(ref.path, ref.artifact_type)
    if table is None:
        return None
    if not set(FRAME_COLUMNS).issubset(table.columns):
        logger.info(f"'{ref.path.name}' carries no ('frame', 'time_ps') axis; cannot build a series.")
        return None

    name = metric_name(ref.prefix, selected)
    if schema.row_scope == ROW_SCOPE_EVENT or selected.per_frame == PER_FRAME_COUNT:
        axis = index
        if axis is None:
            axis = union_frame_index([table])
            logger.warning(
                f"'{ref.path.name}' is an event table and no frame axis was supplied. Inferring "
                "it from the file's own rows: trailing frames in which nothing happened cannot "
                "be recovered this way, so counts may be biased upward. Pass index= from "
                "amberscope.analysis.frames.frame_index()."
            )
        dense = densify_counts(table, name="_count", index=axis)
        if dense is None or dense.empty:
            return None
        series = _as_series(dense, "_count", name)
        column_name = None
    else:
        column_name = _value_column(schema, selected)
        if column_name is None or column_name not in table.columns:
            logger.info(
                f"'{ref.path.name}' declares metric '{name}' on column '{column_name}', which the file does not carry."
            )
            return None
        dense = table if index is None else densify_values(table, column=column_name, index=index, how="mean")
        if dense is None or dense.empty:
            return None
        series = _as_series(dense, column_name, name)

    unit, label = _unit_and_label(schema, selected, column_name)
    series.attrs.update(
        {
            "artifact": ref.artifact_type.__name__,
            "row_scope": schema.row_scope,
            "metric": name,
            "unit": unit,
            "label": label,
        }
    )
    return series


# ---------------------------------------------------------------- read_detail


def read_detail(
    source: Union[str, Path, OutputRef],
    column: str,
    *,
    index: Optional[pd.DataFrame] = None,
    how: str = "mean",
) -> Optional[pd.DataFrame]:
    """Reduce a magnitude column onto the frame axis, leaving gaps ``NaN``.

    Parameters
    ----------
    source : str or Path or OutputRef
        The output to read.
    column : str
        The magnitude column, e.g. ``"distance_angstrom"``.
    index : pandas.DataFrame, optional
        The trial frame axis.  Frames with no event stay ``NaN``.
    how : str, default "mean"
        Any pandas groupby reduction (``"mean"``, ``"min"``, ``"max"``).

    Returns
    -------
    pandas.DataFrame or None
        Columns ``frame``, ``time_ps`` and ``column``, or ``None`` when the file
        cannot be read or does not carry the column.  ``attrs`` carries the
        column's ``unit`` and ``label``.

    Notes
    -----
    Gaps are **never** zero-filled, unlike :func:`read_series` on an event table.
    A frame with no H-bond has no H-bond distance -- it does not have a distance
    of zero.  Zero-filling here would fabricate data and drag every reported
    mean toward zero, which is why magnitudes are
    :data:`~amberscope.analysis.schema.ROLE_DETAIL` and are never trial metrics.
    """
    ref = ref_for(source)
    if ref is None:
        return None

    table = read_table(ref.path, ref.artifact_type)
    if table is None:
        return None
    if column not in table.columns or not set(FRAME_COLUMNS).issubset(table.columns):
        logger.info(f"'{ref.path.name}' does not carry a per-frame column '{column}'.")
        return None

    detail = densify_values(table, column=column, index=index, how=how)
    if detail is None or detail.empty:
        return None

    detail = detail.assign(
        frame=pd.to_numeric(detail["frame"], errors="coerce").astype("int64"),
        time_ps=pd.to_numeric(detail["time_ps"], errors="coerce").astype("float64"),
        **{column: pd.to_numeric(detail[column], errors="coerce").astype("float64")},
    )
    detail = detail.loc[:, list(FRAME_COLUMNS) + [column]]

    declared = ref.schema.column(column)
    detail.attrs.update(
        {
            "artifact": ref.artifact_type.__name__,
            "row_scope": ref.schema.row_scope,
            "column": column,
            "unit": "" if declared is None else declared.unit,
            "label": "" if declared is None else declared.label,
        }
    )
    return detail


# ------------------------------------------------------------- read_directory


def read_directory(directory: Union[str, Path]) -> dict[str, pd.DataFrame]:
    """Return ``{metric name: canonical series}`` for a directory of outputs.

    Every metric-bearing output in ``directory`` is read into the
    :func:`read_series` contract against **one shared frame axis**, built from
    the directory's frame-dense sources exactly as ``ScopeTrialCollector`` does:
    :func:`~amberscope.analysis.frames.frame_index` over the frame-scoped
    outputs, falling back (with a warning) to the union of the event tables'
    frames when the directory has no frame-dense source at all.

    Parameters
    ----------
    directory : str or Path
        Walked recursively by :func:`discover`.

    Returns
    -------
    dict[str, pandas.DataFrame]
        Keyed by :func:`~amberscope.analysis.schema.metric_name`.  Reductions and
        opaque outputs contribute nothing by design.
    """
    refs = discover(directory)
    dense = [ref.path for ref in refs if ref.schema.row_scope == ROW_SCOPE_FRAME]
    events = [ref.path for ref in refs if ref.schema.row_scope == ROW_SCOPE_EVENT]

    axis = frame_index(*(read_table(path) for path in dense))
    if axis is None:
        axis = union_frame_index([read_table(path) for path in events])
        if axis is not None:
            logger.warning(
                f"'{directory}' has no frame-dense output (no RMSD series, no watpocket table). "
                "Inferring the frame axis from the union of its event tables: trailing frames in "
                "which nothing happened cannot be recovered, so counts may be biased upward."
            )

    series: dict[str, pd.DataFrame] = {}
    for ref in refs:
        for declared in ref.schema.metrics:
            name = metric_name(ref.prefix, declared)
            frame = read_series(ref, metric=declared.name, index=axis)
            if frame is None:
                continue
            if name in series:
                logger.warning(f"Two outputs in '{directory}' both provide metric '{name}'; keeping the first.")
                continue
            series[name] = frame
    return series
