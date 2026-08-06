"""Frame-axis construction and dense-with-zero-fill densification.

An event table (H-bonds, salt bridges, water bridges) only contains rows for
frames in which an event occurred.  A frame with zero protein-ligand H-bonds
produces no row at all.  Counting those rows *as they are* therefore answers
"mean count given at least one event", not "mean count", and systematically
over-estimates.

The fix is to build the trial's real frame axis from a frame-dense source and
left-merge the counts onto it, filling the gaps with ``0``.
:class:`~amberscope.worknodes.analysis.report.AnalysisHTMLReport` already did
this correctly with private helpers; the collector re-derived a worse version.
Both now share these.

Magnitudes are the deliberate exception -- see
:mod:`amberscope.analysis.schema` for why :func:`densify_values` leaves gaps as
``NaN`` instead of ``0``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Iterable, Optional

import pandas as pd

__all__ = (
    "DAT_VALUE_COLUMN",
    "FRAME_COLUMNS",
    "densify_counts",
    "densify_values",
    "frame_index",
    "read_frame_source",
    "union_frame_index",
)

#: The two columns that together identify a frame across every analysis output.
FRAME_COLUMNS: tuple[str, str] = ("frame", "time_ps")

#: Name given to the third, headerless column of a whitespace ``.dat`` series.
#:
#: This is the same name :data:`amberscope.analysis.schema.SCHEMAS` declares for
#: it (``Column("value", unit="angstrom", ..., role=ROLE_METRIC)``).  It used to
#: be ``"_value"`` here and ``"value"`` there, so a caller that looked the column
#: up by its declared name never found it.  The constant is not imported from
#: :mod:`amberscope.analysis.schema` on purpose: that module imports artifact
#: classes, and this one is deliberately dependency-free so the densification
#: primitives stay usable from anywhere.
DAT_VALUE_COLUMN: str = "value"


def read_frame_source(path: Optional[Path]) -> Optional[pd.DataFrame]:
    """Read one analysis file as a dataframe, or return ``None``.

    Parameters
    ----------
    path : Path, optional
        A ``.dat`` (``frame time_ps value``, ``#``-commented) or ``.csv`` file.

    Returns
    -------
    pandas.DataFrame or None
        ``None`` when the path is missing, unreadable, or of an unsupported
        suffix.
    """
    if path is None or not Path(path).exists():
        return None
    path = Path(path)
    try:
        if path.suffix == ".dat":
            return pd.read_csv(path, comment="#", sep=r"\s+", names=[*FRAME_COLUMNS, DAT_VALUE_COLUMN])
        if path.suffix == ".csv":
            return pd.read_csv(path)
    except (OSError, ValueError, pd.errors.ParserError):
        return None
    return None


def frame_index(*sources: object) -> Optional[pd.DataFrame]:
    """Return the deduped, sorted ``frame``/``time_ps`` axis for a trial.

    Parameters
    ----------
    *sources : Path or pandas.DataFrame or None
        Candidate frame-dense sources, in priority order.  Paths are read via
        :func:`read_frame_source`; dataframes are used as-is.  Anything without
        both frame columns is skipped.

    Returns
    -------
    pandas.DataFrame or None
        A two-column frame axis, or ``None`` when no source carried one.

    Notes
    -----
    Only the **first** usable source is used, not the union: a frame-dense
    source already spans the whole trajectory, and unioning several would let a
    truncated one silently extend the axis of another.  Callers that must fall
    back to the union of event tables should say so in a log line, because
    trailing all-zero frames cannot be recovered that way.
    """
    for source in sources:
        dataframe = source if isinstance(source, pd.DataFrame) else read_frame_source(source)  # type: ignore[arg-type]
        if dataframe is None or not set(FRAME_COLUMNS).issubset(dataframe.columns):
            continue
        axis = dataframe.loc[:, list(FRAME_COLUMNS)].drop_duplicates().sort_values(list(FRAME_COLUMNS))
        if axis.empty:
            continue
        return axis.reset_index(drop=True)
    return None


def union_frame_index(frames: Iterable[object]) -> Optional[pd.DataFrame]:
    """Return the union of the frame axes of several sources.

    The inferred-axis fallback for a trial that has no frame-dense source at
    all.  It cannot recover trailing frames in which nothing happened anywhere,
    so callers must warn when they use it.
    """
    axes: list[pd.DataFrame] = []
    for source in frames:
        dataframe = source if isinstance(source, pd.DataFrame) else read_frame_source(source)  # type: ignore[arg-type]
        if dataframe is None or not set(FRAME_COLUMNS).issubset(dataframe.columns):
            continue
        axes.append(dataframe.loc[:, list(FRAME_COLUMNS)])
    if not axes:
        return None
    merged = pd.concat(axes, ignore_index=True).drop_duplicates().sort_values(list(FRAME_COLUMNS))
    return merged.reset_index(drop=True) if not merged.empty else None


def densify_counts(
    events: Optional[pd.DataFrame],
    *,
    name: str,
    index: Optional[pd.DataFrame] = None,
) -> Optional[pd.DataFrame]:
    """Collapse an event table to a per-frame count, zero-filling empty frames.

    Parameters
    ----------
    events : pandas.DataFrame, optional
        A long event table carrying ``frame`` and ``time_ps``.
    name : str
        Name for the resulting count column.
    index : pandas.DataFrame, optional
        The trial frame axis from :func:`frame_index`.  When given, frames
        absent from ``events`` are emitted with a count of ``0`` -- this is what
        keeps the mean honest.  When ``None``, only frames that produced an
        event appear, which biases every downstream average upward.

    Returns
    -------
    pandas.DataFrame or None
        Columns ``frame``, ``time_ps``, ``name``; ``None`` when ``events`` is
        ``None``.
    """
    if events is None:
        return None
    columns = list(FRAME_COLUMNS)
    if events.empty or not set(columns).issubset(events.columns):
        counts = pd.DataFrame(columns=columns + [name])
    else:
        counts = events.groupby(columns, as_index=False).size().rename(columns={"size": name}).sort_values(columns)
    if index is None:
        return counts.reset_index(drop=True)
    merged = index.merge(counts, on=columns, how="left")
    merged[name] = merged[name].fillna(0).astype(int)
    return merged.sort_values(columns).reset_index(drop=True)


def densify_values(
    events: Optional[pd.DataFrame],
    *,
    column: str,
    index: Optional[pd.DataFrame] = None,
    how: str = "mean",
) -> Optional[pd.DataFrame]:
    """Reduce a magnitude column onto the frame axis, leaving gaps as ``NaN``.

    Parameters
    ----------
    events : pandas.DataFrame, optional
        Source table carrying ``frame``, ``time_ps`` and ``column``.
    column : str
        The magnitude column to reduce.
    index : pandas.DataFrame, optional
        The trial frame axis.  Frames with no row stay ``NaN``.
    how : str, default "mean"
        Any pandas groupby reduction name (``"mean"``, ``"min"``, ``"max"``).

    Returns
    -------
    pandas.DataFrame or None
        Columns ``frame``, ``time_ps``, ``column``.

    Notes
    -----
    Gaps are **not** zero-filled, unlike :func:`densify_counts`.  A frame with
    no H-bond has no H-bond distance -- it does not have a distance of zero.
    This is why magnitudes are report-only detail and never trial metrics.
    """
    if events is None:
        return None
    columns = list(FRAME_COLUMNS)
    if events.empty or not set(columns + [column]).issubset(events.columns):
        reduced = pd.DataFrame(columns=columns + [column])
    else:
        reduced = events.groupby(columns, as_index=False)[column].agg(how).sort_values(columns)
    if index is None:
        return reduced.reset_index(drop=True)
    return index.merge(reduced, on=columns, how="left").sort_values(columns).reset_index(drop=True)
