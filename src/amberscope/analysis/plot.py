"""The public plotting layer: tidy frames in, ``plotly`` figures out.

Every plot amberscope draws used to live inside
:mod:`amberscope.worknodes.analysis.report`, as ten private ``_*_html`` card
builders that each did four unrelated things at once -- read a file, reduce it,
build a figure, and serialize that figure to an HTML fragment.  A user who
wanted the *figure* -- to restyle it, to drop it into a notebook, to combine it
with something else -- had no way to get one.

This module separates those concerns:

* the **primitives** (:func:`timeseries`, :func:`distribution`,
  :func:`joint_distribution`, :func:`bars`, :func:`heatmap`, :func:`errorbars`,
  :func:`barcode`) take a tidy dataframe and return a ``plotly``
  :class:`~plotly.graph_objects.Figure`.  **They never return HTML.**  That is
  the entire point: a caller who wants their own styling stops at the figure.
* :func:`figure_html` is the only thing in the package that renders, and
  :class:`PlotlyBundle` is the only thing that decides which figure carries the
  ``plotly.js`` bundle.
* :data:`PLOTTERS` maps an artifact class to the plot that artifact deserves,
  mirroring :data:`~amberscope.analysis.schema.SCHEMAS`, and :func:`for_artifact`
  / :func:`for_directory` turn a path on disk into figures without the caller
  naming a producer.

Axis titles come from the schema, never from a literal
--------------------------------------------------------

``report.py`` hardcoded ``"Donor-acceptor distance (Å)"`` beside the H-bond
card, so the label of a column and the unit of that same column could -- and
did -- drift from what :data:`~amberscope.analysis.schema.SCHEMAS` said.  Here
every axis title is resolved through
:attr:`~amberscope.analysis.schema.Column.axis_title` or
:attr:`~amberscope.analysis.schema.Metric.axis_title`.  The only strings this
module writes itself are the names of *chart-structural* axes that correspond to
no data column at all -- a histogram's frequency axis, for instance.

Examples
--------
>>> from pathlib import Path
>>> from amberscope.analysis import plot
>>> figure = plot.for_artifact(Path("ligand-rmsd_sys.dat"))   # doctest: +SKIP
>>> figure.layout.yaxis.title.text                            # doctest: +SKIP
'Ligand RMSD (Å)'
>>> html = plot.figure_html(figure)                           # doctest: +SKIP
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Optional, Sequence, Union

import numpy as np
import pandas as pd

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

from amberscope.analysis.frames import FRAME_COLUMNS, densify_counts, frame_index
from amberscope.analysis.schema import (
    DIALECT_OPAQUE,
    PER_FRAME_COUNT,
    ROW_SCOPE_OPAQUE,
    SCHEMAS,
    AnalysisSchema,
    Metric,
    axis_title_for,
    label_for,
    metric_name,
    schema_for,
)
from amberscope.artifacts.analysis import (
    ScopeLigandPoseRMSDBlockSummaryCSVFile,
    ScopeLigandPoseRMSDDataFile,
    ContactFrequencyBlockSummaryCSVFile,
    ContactFrequencySummaryCSVFile,
    LigandRotatableBondDihedralsCSVFile,
    ProLIFContactsCSVFile,
    ProteinLigandSaltBridgeCSVFile,
    ProteinLigandWaterBridgeCSVFile,
    ScopeREMConvergenceCSV,
    ScopeREMDiffusionCSV,
    ScopeREMExchangeAcceptanceCSV,
    ScopeREMExchangeFluxCSV,
    ScopeREMOccupancyCSV,
    ScopeREMReplicaFlowCSV,
    ScopeREMRoundTripCSV,
    ScopeREMTraversalTimeCSV,
    ScopeREMWalkerDriftCSV,
    ScopeTrialStatsCSV,
    ScopeTrialSummaryCSV,
    WatpocketCSVFile,
)

if TYPE_CHECKING:  # pragma: no cover - typing only, plotly is imported lazily
    from plotly.graph_objects import Figure
else:  # pragma: no cover - runtime alias so annotations stay cheap
    Figure = Any

__all__ = (
    "BUNDLE_CDN",
    "BUNDLE_INLINE",
    "LAYOUT",
    "PLOTTERS",
    "PlotlyBundle",
    "barcode",
    "bars",
    "distribution",
    "errorbars",
    "figure_html",
    "for_artifact",
    "for_directory",
    "heatmap",
    "joint_distribution",
    "plotter_for",
    "ridgeline",
    "timeseries",
)

logger = logging.getLogger(__name__)

#: Shared ``update_layout`` payload so every amberscope figure looks like part of
#: one dashboard.  Hoisted verbatim from ``report.py``'s private ``_LAYOUT``.
#: ``plotly.express`` constructors accept ``template`` but not ``margin``, which
#: is why this is applied through ``update_layout`` rather than at construction.
LAYOUT: dict[str, Any] = dict(template="plotly_white", margin=dict(l=55, r=20, t=50, b=45))

#: Default figure height, in pixels, for a single-panel card.
_HEIGHT = 380
#: Default figure height for the stacked per-torsion panels.
_PANEL_HEIGHT = 300

#: Chart-structural axis titles.  These name the *chart's* own axis, not a data
#: column, so there is no schema entry that could supply them.
_COUNT_AXIS_TITLE = "Count"
_DENSITY_AXIS_TITLE = "Normalized density"

#: How :class:`PlotlyBundle` may deliver ``plotly.js``.  ``report.py`` uses
#: ``"cdn"`` and ``trialreport.py`` uses ``"inline"``; both remain valid and are
#: deliberately *not* unified.
BUNDLE_CDN = "cdn"
BUNDLE_INLINE = "inline"
_BUNDLE_MODES: frozenset[str] = frozenset({BUNDLE_CDN, BUNDLE_INLINE, "directory", "require"})

#: Watpocket's canonical count column and the historical name it replaced.
_WATPOCKET_COUNT_COLUMNS = ("water_count", "total_count")


# --------------------------------------------------------------- schema titles


def _metric_axis_titles() -> dict[str, str]:
    """Return ``{metric_name: axis_title}`` for every metric in :data:`SCHEMAS`.

    Built once at import, exactly as ``trialreport._METRIC_TITLES`` is, so a
    long-format metric name emitted by ``ScopeTrialCollector`` always resolves
    to the same axis title the producing artifact declares.
    """
    titles: dict[str, str] = {}
    for artifact_type, schema in SCHEMAS.items():
        prefix = getattr(artifact_type, "prefix", artifact_type.__name__)
        for metric in schema.metrics:
            titles[metric_name(prefix, metric)] = metric.axis_title
    return titles


def _column_axis_titles() -> dict[str, str]:
    """Return ``{column_name: axis_title}`` for every unambiguous declared column.

    A column name declared by several artifacts with *different* units --
    ``block_mean`` is ``angstrom`` for an RMSD summary and ``fraction`` for a
    contact summary -- has no context-free title, so it is deliberately omitted.
    Those are resolved per artifact by :func:`_apply_titles` instead.
    """
    seen: dict[str, set[str]] = {}
    labels: dict[str, set[str]] = {}
    for schema in SCHEMAS.values():
        for column in schema.columns:
            seen.setdefault(column.name, set()).add(column.axis_title)
            labels.setdefault(column.name, set()).add(column.label)
    titles: dict[str, str] = {}
    for name, axis_titles in seen.items():
        if len(axis_titles) == 1:
            titles[name] = next(iter(axis_titles))
        elif len(labels[name]) == 1:
            titles[name] = next(iter(labels[name]))
    return titles


#: Built once at import: :data:`SCHEMAS` is a module-level constant.
_METRIC_AXIS_TITLES: dict[str, str] = _metric_axis_titles()
_COLUMN_AXIS_TITLES: dict[str, str] = _column_axis_titles()


def _column_title(name: str, *, artifact: Optional[type] = None) -> str:
    """Return the declared axis title for a column, falling back to its name.

    Parameters
    ----------
    name : str
        A column name as it appears in the file's header.
    artifact : type, optional
        The producing artifact class.  When given, its own declaration wins over
        the context-free table -- which is what disambiguates a column name that
        several artifacts declare with different units.
    """
    if artifact is not None:
        declared = axis_title_for(artifact, name)
        if declared:
            return declared
    return _COLUMN_AXIS_TITLES.get(name, name)


def _metric_title(metric: str) -> str:
    """Return the declared axis title for a long-format metric name."""
    return _METRIC_AXIS_TITLES.get(metric, metric)


def _apply_titles(
    figure: Figure,
    *,
    artifact: Optional[type] = None,
    x: Optional[str] = None,
    y: Optional[str] = None,
) -> Figure:
    """Overwrite a figure's axis titles with the schema's, in place.

    Primitives set a best-effort, context-free title from the column name alone.
    A plotter knows which artifact it is drawing, so it calls this to replace
    those with the producing artifact's own declarations.
    """
    if x is not None:
        figure.update_xaxes(title_text=_column_title(x, artifact=artifact))
    if y is not None:
        figure.update_yaxes(title_text=_column_title(y, artifact=artifact))
    return figure


# ------------------------------------------------------------------- rendering


class PlotlyBundle:
    """Hands the ``plotly.js`` bundle to whichever figure renders first.

    The bundle used to be hardcoded onto the ligand-RMSD figure in ``report.py``.
    When that one artifact was missing -- a binder leg has no ligand-RMSD chain
    -- *every* plot in the report rendered blank, because no figure carried the
    library.  Whichever figure happens to render first now carries it.

    Parameters
    ----------
    include : str or bool, default "cdn"
        What the first figure is handed.  ``"cdn"`` links the CDN copy (what the
        per-system :class:`~amberscope.worknodes.analysis.report.AnalysisHTMLReport`
        uses); ``"inline"`` embeds the whole library in the document (what
        :class:`~amberscope.worknodes.trialreport.ScopeTrialReport` uses, because
        its report is meant to survive without a network).  Both are supported
        deliberately: the two callers have different distribution requirements
        and are **not** unified.

    Raises
    ------
    ValueError
        If ``include`` is an unrecognized string.

    Examples
    --------
    >>> bundle = PlotlyBundle()
    >>> bundle.take(), bundle.take(), bundle.take()
    ('cdn', False, False)
    >>> PlotlyBundle("inline").take()
    'inline'
    """

    def __init__(self, include: Union[str, bool] = BUNDLE_CDN) -> None:
        if isinstance(include, str) and include not in _BUNDLE_MODES:
            err_msg = f"include must be one of {sorted(_BUNDLE_MODES)} or a bool. Got: {include!r}"
            logger.error(err_msg)
            raise ValueError(err_msg)
        self._include = include
        self._emitted = False

    def __repr__(self) -> str:
        return f"{type(self).__name__}(include={self._include!r}, emitted={self._emitted})"

    @property
    def include(self) -> Union[str, bool]:
        """What the first figure is handed."""
        return self._include

    @property
    def emitted(self) -> bool:
        """Whether some figure has already taken the bundle."""
        return self._emitted

    def take(self) -> Union[str, bool]:
        """Return the bundle once, then ``False`` for every subsequent figure."""
        if self._emitted:
            return False
        self._emitted = True
        return self._include


def figure_html(
    figure: Figure,
    bundle: Optional[PlotlyBundle] = None,
    *,
    include_plotlyjs: Optional[Union[str, bool]] = None,
) -> str:
    """Serialize a figure to an embeddable HTML fragment.

    The only function in this module that produces HTML.  Everything else
    returns figures, so a caller who wants their own styling never has to parse
    a string back apart.

    Parameters
    ----------
    figure : plotly.graph_objects.Figure
        The figure to render.
    bundle : PlotlyBundle, optional
        When given, the ``plotly.js`` decision is delegated to it -- so exactly
        one figure in a document carries the library.
    include_plotlyjs : str or bool, optional
        Explicit override, forwarded straight to ``Figure.to_html``.  Wins over
        ``bundle``.  When both are ``None`` the fragment links the CDN copy, so a
        standalone fragment works on its own.

    Returns
    -------
    str
        An HTML fragment (``full_html=False``).
    """
    if include_plotlyjs is None:
        include_plotlyjs = bundle.take() if bundle is not None else BUNDLE_CDN
    rendered = figure.to_html(full_html=False, include_plotlyjs=include_plotlyjs)
    return str(rendered)


# ------------------------------------------------------------------ primitives


def _empty_figure(message: str = "", *, height: int = _HEIGHT) -> Figure:
    """Return a styled, trace-less figure carrying an explanatory annotation.

    The figure analogue of ``report.py``'s ``_missing_html``: a missing or empty
    input degrades to something renderable rather than raising.
    """
    import plotly.graph_objects as go

    figure = go.Figure()
    figure.update_layout(height=height, **LAYOUT)
    if message:
        figure.add_annotation(text=message, showarrow=False, xref="paper", yref="paper", x=0.5, y=0.5)
    return figure


def _is_empty(frame: Optional[pd.DataFrame]) -> bool:
    """Return whether a dataframe is absent or carries no rows."""
    return frame is None or len(frame) == 0


def _x_column(frame: pd.DataFrame) -> Optional[str]:
    """Return the frame's time axis: ``time_ps`` when present, else ``frame``."""
    for name in ("time_ps", "frame"):
        if name in frame.columns:
            return name
    return None


def timeseries(
    series: Optional[pd.DataFrame],
    *,
    title: Optional[str] = None,
    overlay: Optional[str] = None,
) -> Figure:
    """Plot one or more per-frame series against time.

    Parameters
    ----------
    series : pandas.DataFrame, optional
        A tidy frame in the shape :func:`amberscope.analysis.load.read_series`
        emits: ``frame``, ``time_ps``, ``metric``, ``value``.  A frame carrying
        only ``frame``/``time_ps`` plus a single value column is accepted too,
        and is treated as one unnamed metric.
    title : str, optional
        Figure title.  Defaults to the metric's declared label when the frame
        carries exactly one metric.
    overlay : str, optional
        An additional column whose distinct values become separate traces --
        ``"trial"``, say, or ``"lambda"``.  ``None`` (the default) draws one
        trace per ``metric``.

    Returns
    -------
    plotly.graph_objects.Figure
        A line plot.  An absent or empty ``series`` yields an annotated empty
        figure rather than raising.

    Notes
    -----
    The y-axis title comes from :data:`SCHEMAS`.  When several metrics share the
    plot and they declare a common unit, the axis is titled with that unit; when
    they do not, the axis is left untitled rather than guessing.
    """
    import plotly.graph_objects as go

    if _is_empty(series):
        return _empty_figure("No series to plot.")
    assert series is not None  # narrowed by _is_empty; mypy cannot see through it
    tidy = _as_tidy_series(series)
    if _is_empty(tidy):
        return _empty_figure("Series carried no plottable values.")

    x_col = _x_column(tidy)
    if x_col is None:
        return _empty_figure("Series carried no frame or time axis.")

    group_columns = [column for column in ("metric", overlay) if column and column in tidy.columns]
    figure = go.Figure()
    if group_columns:
        for key, group in tidy.groupby(group_columns, sort=True):
            keys = key if isinstance(key, tuple) else (key,)
            name = " / ".join(str(part) for part in keys)
            figure.add_trace(go.Scatter(x=group[x_col], y=group["value"], mode="lines", name=name))
    else:
        figure.add_trace(go.Scatter(x=tidy[x_col], y=tidy["value"], mode="lines", name="value"))

    metrics = sorted({str(name) for name in tidy["metric"].dropna().unique()}) if "metric" in tidy.columns else []
    figure.update_layout(
        title=title if title is not None else _shared_metric_label(metrics),
        xaxis_title=_column_title(x_col),
        yaxis_title=_shared_metric_axis_title(metrics),
        height=_HEIGHT,
        **LAYOUT,
    )
    return figure


def distribution(
    frame: Optional[pd.DataFrame],
    column: str,
    *,
    bins: Optional[int] = None,
    range: Optional[tuple[float, float]] = None,  # noqa: A002 - mirrors numpy/plotly naming
    density: bool = False,
    title: Optional[str] = None,
) -> Figure:
    """Plot the marginal distribution of one column.

    Parameters
    ----------
    frame : pandas.DataFrame, optional
        Any table carrying ``column``.
    column : str
        The column to histogram.  Its axis title is read from :data:`SCHEMAS`.
    bins : int, optional
        Number of bins.  ``None`` lets plotly choose, unless ``density`` is set.
    range : tuple of float, optional
        ``(low, high)`` limits for the value axis.  Required together with
        ``density`` for a normalized curve over a fixed domain -- a torsion
        density, for instance, spans ``(-180, 180)`` whether or not the
        trajectory sampled all of it.
    density : bool, default False
        Draw a normalized density *line* rather than a histogram.  This is the
        torsion-panel shape ``report.py`` builds by hand with ``numpy.histogram``.
    title : str, optional
        Figure title.

    Returns
    -------
    plotly.graph_objects.Figure
    """
    import plotly.graph_objects as go

    if _is_empty(frame) or column not in frame.columns:  # type: ignore[union-attr]
        return _empty_figure(f"No {column} values to plot.")
    assert frame is not None
    values = pd.to_numeric(frame[column], errors="coerce").dropna()
    if values.empty:
        return _empty_figure(f"No {column} values to plot.")

    if density:
        nbins = bins if bins and bins > 0 else 72
        hist, edges = np.histogram(values.to_numpy(), bins=nbins, range=range, density=True)
        centers = 0.5 * (edges[:-1] + edges[1:])
        figure = go.Figure(go.Scatter(x=centers, y=hist, mode="lines", name=column))
        y_title = _DENSITY_AXIS_TITLE
    else:
        kwargs: dict[str, Any] = {"x": values, "name": column}
        if bins and bins > 0:
            kwargs["nbinsx"] = bins
        figure = go.Figure(go.Histogram(**kwargs))
        y_title = _COUNT_AXIS_TITLE

    figure.update_layout(
        title=title if title is not None else _column_title(column),
        xaxis_title=_column_title(column),
        yaxis_title=y_title,
        height=_HEIGHT,
        showlegend=False,
        **LAYOUT,
    )
    if range is not None:
        figure.update_xaxes(range=list(range))
    return figure


def joint_distribution(
    frame: Optional[pd.DataFrame],
    x: str,
    y: str,
    *,
    bins: int = 40,
    title: Optional[str] = None,
) -> Figure:
    """Plot the 2D density of two columns against each other.

    The H-bond distance-versus-angle card: the per-event "specifics" a truncated
    50-row table was gesturing at, surfaced as the *shape* of the distribution.
    Pooled across all donor-acceptor pairs.

    Parameters
    ----------
    frame : pandas.DataFrame, optional
        An event table carrying both ``x`` and ``y``.
    x, y : str
        Column names.  Their axis titles are read from :data:`SCHEMAS`.
    bins : int, default 40
        Bin count on each axis.
    title : str, optional
        Figure title.

    Returns
    -------
    plotly.graph_objects.Figure
    """
    import plotly.graph_objects as go

    if _is_empty(frame) or not {x, y}.issubset(frame.columns):  # type: ignore[union-attr]
        return _empty_figure(f"No paired {x} / {y} values to plot.")
    assert frame is not None
    paired = frame.loc[:, [x, y]].apply(pd.to_numeric, errors="coerce").dropna()
    if paired.empty:
        return _empty_figure(f"No paired {x} / {y} values to plot.")

    figure = go.Figure(
        go.Histogram2d(
            x=paired[x],
            y=paired[y],
            nbinsx=bins,
            nbinsy=bins,
            colorscale="Blues",
        )
    )
    figure.update_layout(
        title=title if title is not None else f"{_column_title(x)} vs {_column_title(y)}",
        xaxis_title=_column_title(x),
        yaxis_title=_column_title(y),
        height=_HEIGHT,
        **LAYOUT,
    )
    return figure


def bars(
    frame: Optional[pd.DataFrame],
    *,
    x: str,
    y: str,
    error: Optional[str] = None,
    orientation: str = "h",
    title: Optional[str] = None,
) -> Figure:
    """Plot a bar chart, with optional symmetric error bars.

    Parameters
    ----------
    frame : pandas.DataFrame, optional
        The table to draw.  Row order is preserved -- callers that need
        sequence order (per-residue RMSF) sort by ``resid`` *before* calling,
        because sorting by magnitude scrambles the axis that makes a flexible
        loop legible as a contiguous region.
    x, y : str
        Columns mapped to the x and y axes literally.  With
        ``orientation="h"`` the categorical column is ``y`` and the measured one
        is ``x``; with ``"v"`` it is the other way round.
    error : str, optional
        Column carrying the *half-width* of the error bar, applied to the
        measured axis.
    orientation : {"h", "v"}, default "h"
        Bar direction.
    title : str, optional
        Figure title.

    Returns
    -------
    plotly.graph_objects.Figure
    """
    import plotly.graph_objects as go

    if orientation not in ("h", "v"):
        err_msg = f"orientation must be 'h' or 'v'. Got: {orientation!r}"
        logger.error(err_msg)
        raise ValueError(err_msg)
    if _is_empty(frame) or not {x, y}.issubset(frame.columns):  # type: ignore[union-attr]
        return _empty_figure(f"No {x} / {y} values to plot.")
    assert frame is not None

    error_kwargs: dict[str, Any] = {}
    if error is not None and error in frame.columns:
        widths = pd.to_numeric(frame[error], errors="coerce").fillna(0.0).to_numpy()
        axis = "error_x" if orientation == "h" else "error_y"
        error_kwargs[axis] = dict(type="data", array=widths, visible=True)

    figure = go.Figure(go.Bar(x=frame[x], y=frame[y], orientation=orientation, **error_kwargs))
    categorical, measured = (y, x) if orientation == "h" else (x, y)
    figure.update_layout(
        title=title if title is not None else _column_title(measured),
        xaxis_title=_column_title(x),
        yaxis_title=_column_title(y),
        height=max(_HEIGHT, 24 * len(frame) + 120),
        **LAYOUT,
    )
    if categorical == y:
        figure.update_yaxes(type="category")
    else:
        figure.update_xaxes(type="category")
    return figure


def heatmap(
    frame: Optional[pd.DataFrame],
    *,
    index: str,
    columns: str,
    values: str,
    title: Optional[str] = None,
    colorscale: str = "Blues",
    zmin: Optional[float] = None,
    zmax: Optional[float] = None,
) -> Figure:
    """Pivot a long table and draw it as a heatmap.

    Parameters
    ----------
    frame : pandas.DataFrame, optional
        A long table with one row per ``(index, columns)`` cell.
    index, columns, values : str
        Column names for the pivot's rows, columns and cell values.
    title : str, optional
        Figure title.
    colorscale : str, default "Blues"
        Plotly colorscale name.
    zmin, zmax : float, optional
        Fixed color limits.  Pin these for an occupancy heatmap so two systems
        are comparable at a glance.

    Returns
    -------
    plotly.graph_objects.Figure
    """
    import plotly.graph_objects as go

    required = {index, columns, values}
    if _is_empty(frame) or not required.issubset(frame.columns):  # type: ignore[union-attr]
        return _empty_figure(f"No {values} values to pivot.")
    assert frame is not None
    pivot = frame.pivot_table(index=index, columns=columns, values=values, aggfunc="mean")
    if pivot.empty:
        return _empty_figure(f"No {values} values to pivot.")

    figure = go.Figure(
        go.Heatmap(
            z=pivot.to_numpy(),
            x=[str(label) for label in pivot.columns],
            y=[str(label) for label in pivot.index],
            colorscale=colorscale,
            zmin=zmin,
            zmax=zmax,
        )
    )
    figure.update_layout(
        title=title if title is not None else _column_title(values),
        xaxis_title=_column_title(columns),
        yaxis_title=_column_title(index),
        height=max(_HEIGHT, 24 * len(pivot) + 140),
        **LAYOUT,
    )
    return figure


def errorbars(
    blocks: Optional[pd.DataFrame],
    *,
    x: str,
    y: str,
    ci: tuple[str, str] = ("ci_low", "ci_high"),
    overlay: Optional[str] = None,
    title: Optional[str] = None,
) -> Figure:
    """Plot per-block means with confidence-interval whiskers.

    A drifting series shows up here as a trend across blocks; a converged one
    does not.  The whisker is the half-width of the interval carried in ``ci``,
    which is a Student-t interval for every amberstudio block summary.

    Parameters
    ----------
    blocks : pandas.DataFrame, optional
        A block-summary table.
    x : str
        The block axis, normally ``"block_index"``.
    y : str
        The summarised quantity, normally ``"block_mean"``.
    ci : tuple of str, default ("ci_low", "ci_high")
        Column names of the interval bounds.  When either is absent the plot is
        drawn without whiskers rather than failing.
    overlay : str, optional
        A column whose distinct values become separate traces.
    title : str, optional
        Figure title.

    Returns
    -------
    plotly.graph_objects.Figure
    """
    import plotly.graph_objects as go

    if _is_empty(blocks) or not {x, y}.issubset(blocks.columns):  # type: ignore[union-attr]
        return _empty_figure(f"No {y} values to plot.")
    assert blocks is not None

    low, high = ci
    has_ci = {low, high}.issubset(blocks.columns)

    def _trace(group: pd.DataFrame, name: str) -> Any:
        error_y = None
        if has_ci:
            half = 0.5 * (
                pd.to_numeric(group[high], errors="coerce") - pd.to_numeric(group[low], errors="coerce")
            ).fillna(0.0)
            error_y = dict(type="data", array=half.to_numpy(), visible=True)
        return go.Scatter(
            x=group[x],
            y=pd.to_numeric(group[y], errors="coerce"),
            error_y=error_y,
            mode="markers+lines",
            name=name,
        )

    figure = go.Figure()
    if overlay is not None and overlay in blocks.columns:
        for key, group in blocks.groupby(overlay, sort=True):
            figure.add_trace(_trace(group, str(key)))
    else:
        figure.add_trace(_trace(blocks, y))

    figure.update_layout(
        title=title if title is not None else _column_title(y),
        xaxis_title=_column_title(x),
        yaxis_title=_column_title(y),
        height=_HEIGHT,
        **LAYOUT,
    )
    return figure


def barcode(contacts: Optional[pd.DataFrame], *, top_n: Optional[int] = None) -> Figure:
    """Rebuild the contact barcode from the wide ProLIF table.

    ``ContactBarcodePlot`` writes only a PNG, so the matrix behind it is
    unrecoverable from what lands on disk.  This closes that gap without adding
    a file: the same matrix is recomputed from ``prolif-contacts.csv``, which is
    already an artifact.

    Parameters
    ----------
    contacts : pandas.DataFrame, optional
        Either the wide ProLIF matrix (a four-level ``MultiIndex`` on the
        columns, ``frame`` on the index) or an already-expanded long table with
        ``frame``, ``protein``, ``interaction`` and ``present``.
    top_n : int, optional
        Keep only the ``top_n`` contacts with the highest occupancy.  ``None``
        keeps all of them.

    Returns
    -------
    plotly.graph_objects.Figure
        Contact (rows) against frame (columns), colored by presence.
    """
    import plotly.graph_objects as go

    long_df = _contacts_to_long(contacts)
    if _is_empty(long_df):
        return _empty_figure("No ProLIF contacts to plot.")
    assert long_df is not None

    long_df = long_df.copy()
    long_df["contact_label"] = long_df["protein"].astype(str) + "|" + long_df["interaction"].astype(str)
    occupancy = long_df.groupby("contact_label", dropna=False)["present"].mean().sort_values(ascending=False)
    if top_n is not None:
        occupancy = occupancy.head(top_n)
    selected = long_df[long_df["contact_label"].isin(occupancy.index)]
    matrix = (
        selected.pivot_table(index="contact_label", columns="frame", values="present", aggfunc="max", fill_value=False)
        .reindex(occupancy.index)
        .astype(float)
    )
    if matrix.empty:
        return _empty_figure("No ProLIF contacts to plot.")

    figure = go.Figure(
        go.Heatmap(
            z=matrix.to_numpy(),
            x=[str(label) for label in matrix.columns],
            y=[str(label) for label in matrix.index],
            colorscale="Greys",
            zmin=0.0,
            zmax=1.0,
            showscale=False,
        )
    )
    figure.update_layout(
        title=_column_title("contact_label", artifact=ContactFrequencySummaryCSVFile),
        xaxis_title=_column_title("frame"),
        yaxis_title=_column_title("contact_label", artifact=ContactFrequencySummaryCSVFile),
        height=max(_HEIGHT, 24 * len(matrix) + 140),
        **LAYOUT,
    )
    return figure


# ---------------------------------------------------------------- tidy helpers


def _shared_metric_axis_title(metrics: Sequence[str]) -> str:
    """Return the y-axis title several metrics can share, or ``""``.

    One metric uses its own declared axis title.  Several use the shared one
    when their declarations agree, and nothing at all when they do not -- an
    axis labelled with one of three different quantities is worse than an
    unlabelled one.
    """
    titles = {_metric_title(metric) for metric in metrics}
    return next(iter(titles)) if len(titles) == 1 else ""


def _shared_metric_label(metrics: Sequence[str]) -> str:
    """Return a figure title for a set of metrics, or ``""``."""
    if len(metrics) == 1:
        return _metric_title(metrics[0])
    return ""


def _as_tidy_series(frame: pd.DataFrame) -> pd.DataFrame:
    """Coerce a per-frame table into ``frame``/``time_ps``/``metric``/``value``.

    Accepts what :func:`amberscope.analysis.load.read_series` emits unchanged, and
    also accepts the plain ``frame``/``time_ps``/``<value>`` shape a ``.dat``
    reader produces -- so a plotter never has to know which one it was handed.
    """
    if "value" in frame.columns and "metric" in frame.columns:
        return frame
    axis = [name for name in FRAME_COLUMNS if name in frame.columns]
    candidates = [name for name in frame.columns if name not in axis]
    if not candidates:
        return frame.assign(metric="", value=np.nan).iloc[0:0]
    value_column = "value" if "value" in candidates else candidates[-1]
    tidy = frame.loc[:, axis + [value_column]].rename(columns={value_column: "value"})
    return tidy.assign(metric=value_column)


def _tidy_from_artifact(frame: pd.DataFrame, artifact: type) -> pd.DataFrame:
    """Build the tidy series an artifact's declared metrics describe."""
    schema = schema_for(artifact)
    prefix = getattr(artifact, "prefix", artifact.__name__)
    if schema is None or not schema.metrics:
        return _as_tidy_series(frame)
    axis = [name for name in FRAME_COLUMNS if name in frame.columns]
    pieces: list[pd.DataFrame] = []
    for metric in schema.metrics:
        column = _resolve_metric_column(frame, metric)
        if column is None:
            continue
        piece = frame.loc[:, axis + [column]].rename(columns={column: "value"})
        pieces.append(piece.assign(metric=metric_name(prefix, metric)))
    if not pieces:
        return _as_tidy_series(frame)
    return pd.concat(pieces, ignore_index=True)


def _resolve_metric_column(frame: pd.DataFrame, metric: Metric) -> Optional[str]:
    """Return the column of ``frame`` holding ``metric``'s values, if any.

    A ``.dat`` series declares ``column=None`` because the file has no header;
    its value lives in whatever the reader called the third column.
    """
    if metric.column is not None:
        return metric.column if metric.column in frame.columns else None
    if metric.per_frame == PER_FRAME_COUNT:
        return None
    for name in ("value", "_value"):
        if name in frame.columns:
            return name
    remainder = [name for name in frame.columns if name not in FRAME_COLUMNS]
    return remainder[-1] if remainder else None


def _contacts_to_long(contacts: Optional[pd.DataFrame]) -> Optional[pd.DataFrame]:
    """Expand a wide ProLIF matrix into one boolean row per (frame, contact)."""
    if _is_empty(contacts):
        return None
    assert contacts is not None
    required = {"frame", "protein", "interaction", "present"}
    if required.issubset(contacts.columns):
        return contacts
    if getattr(contacts.columns, "nlevels", 1) < 2:
        return None
    present = contacts.fillna(0).astype(bool)
    long_df = present.stack(list(range(present.columns.nlevels))).reset_index()
    if long_df.shape[1] != 6:
        return None
    long_df.columns = pd.Index(["frame", "ligand", "protein", "interaction", "atoms", "present"])
    # ProLIF writes three header levels (ligand, protein, interaction).  The reader asks
    # for a fourth, which pandas fills with a placeholder; that is not an atom list.
    long_df["atoms"] = long_df["atoms"].where(~long_df["atoms"].astype(str).str.startswith("Unnamed:"), "")
    long_df["present"] = long_df["present"].astype(bool)
    return long_df


def ridgeline(
    frame: pd.DataFrame,
    *,
    group: str,
    x: str,
    y: str,
    title: Optional[str] = None,
    overlap: float = 0.7,
) -> Figure:
    """Stacked, vertically offset filled curves -- one per value of ``group``.

    Built as offset traces on a single axis rather than as subplots, because this module
    has no subplot machinery and multi-panel output is expressed as a ``list[Figure]``
    everywhere else.  A ridgeline is one figure: the comparison it exists to make is
    between curves, which separate panels would break.

    Parameters
    ----------
    frame : pd.DataFrame
        Long table carrying ``group``, ``x`` and ``y``.
    group : str
        Column whose distinct values become the stacked rows, drawn bottom to top in
        sorted order.
    x, y : str
        The shared horizontal axis, and the curve height.
    title : str, optional
        Figure title.
    overlap : float, default 0.7
        Fraction of a row's height a curve may intrude into the row above.  ``0`` stacks
        without overlap; larger values pack more curves into the same height.

    Returns
    -------
    Figure
        Empty-with-a-message when a required column is absent, matching every other
        primitive here: a missing input is a gap in the report, not an exception.
    """
    import plotly.graph_objects as go

    missing = [name for name in (group, x, y) if name not in frame.columns]
    if missing:
        return _empty_figure(f"Ridgeline needs columns {missing}, which the table does not carry.")

    groups = sorted(frame[group].dropna().unique())
    if not groups:
        return _empty_figure("Ridgeline table carried no groups.")

    heights = frame[y].astype(float)
    span = float(heights.max()) if len(heights) else 0.0
    # Normalize so `overlap` means the same thing regardless of the data's magnitude.
    step = (span / (1.0 + max(overlap, 0.0))) if span > 0 else 1.0

    figure = go.Figure()
    for position, key in enumerate(groups):
        rows = frame[frame[group] == key].sort_values(x)
        baseline = position * step
        # Each ridge is drawn as an invisible baseline trace followed by the curve filling
        # `tonexty` down to it. Filling `tonexty` against the *previous ridge* -- the obvious
        # implementation -- shades the region between two curves, so the visible area under
        # row k renders the difference between profiles k and k-1 rather than profile k.
        # That is exactly the "inviting the reader to see structure that is not there" this
        # module refuses elsewhere (ATTMOS/amberscope#18 review).
        figure.add_trace(
            go.Scatter(
                x=rows[x],
                y=[baseline] * len(rows),
                mode="lines",
                line=dict(width=0),
                hoverinfo="skip",
                showlegend=False,
            )
        )
        figure.add_trace(
            go.Scatter(
                x=rows[x],
                y=baseline + rows[y].astype(float),
                mode="lines",
                name=str(key),
                fill="tonexty",
                hovertemplate=f"{group}={key}<br>{x}=%{{x}}<br>{y}=%{{customdata:.4f}}<extra></extra>",
                customdata=rows[y].astype(float),
            )
        )

    figure.update_layout(
        title=title,
        xaxis_title=x,
        yaxis=dict(
            title=str(group),
            tickmode="array",
            tickvals=[position * step for position in range(len(groups))],
            ticktext=[str(key) for key in groups],
        ),
        height=max(_HEIGHT, 46 * len(groups) + 140),
        **LAYOUT,
    )
    return figure


# -------------------------------------------------------------------- plotters


def _dat_series_plot(frame: pd.DataFrame, *, artifact: type, title: Optional[str] = None) -> Figure:
    """Plot a ``frame time_ps value`` RMSD-style series.

    The y-axis title comes from the declared :class:`Metric` rather than from the
    ``value`` :class:`Column`: the two agree on the label but not on how they
    spell the unit, and the metric's spelling is the one the collector and the
    trial report already use.
    """
    return timeseries(_tidy_from_artifact(frame, artifact), title=title)


def _frame_metric_plot(frame: pd.DataFrame, *, artifact: type, title: Optional[str] = None) -> Figure:
    """Plot every declared metric of a frame-dense CSV against time."""
    return timeseries(_tidy_from_artifact(frame, artifact), title=title)


def _watpocket_plot(frame: pd.DataFrame, *, title: Optional[str] = None) -> Figure:
    """Plot pocket water count over time, tolerating the historical column name."""
    working = frame
    if "water_count" not in working.columns:
        legacy = next((name for name in _WATPOCKET_COUNT_COLUMNS if name in working.columns), None)
        if legacy is None:
            return _empty_figure("WatPocket table carried no water-count column.")
        working = working.rename(columns={legacy: "water_count"})
    return _frame_metric_plot(working, artifact=WatpocketCSVFile, title=title)


def _event_table_plot(frame: pd.DataFrame, *, artifact: type, index: Optional[pd.DataFrame] = None) -> list[Figure]:
    """Plot an event table: densified counts, then its detail distributions.

    Counts densify -- a frame with no event plots at ``0``, not as a gap.
    Magnitudes do not: they are undefined on such a frame, so they are drawn as
    a distribution over the events that exist and never as a per-frame series.
    See :mod:`amberscope.analysis.schema`.
    """
    schema = schema_for(artifact)
    figures: list[Figure] = []

    axis = index if index is not None else frame_index(frame)
    count_metric = next((metric for metric in (schema.metrics if schema else ()) if metric.column is None), None)
    if count_metric is not None:
        name = metric_name(getattr(artifact, "prefix", artifact.__name__), count_metric)
        counts = densify_counts(frame, name=name, index=axis)
        if counts is not None and not counts.empty:
            tidy = counts.rename(columns={name: "value"}).assign(metric=name)
            figures.append(timeseries(tidy))

    details = list(schema.detail_columns) if schema else []
    present = [column for column in details if column in frame.columns]
    # The figure *title* is set here rather than left to the primitive's default:
    # the primitive only knows column names, and a title reading
    # "distance_angstrom vs angle_deg" leaks the schema at the user.  The
    # artifact's own label is the thing a reader recognizes.
    subject = label_for(artifact, default=getattr(artifact, "prefix", artifact.__name__))
    if len(present) == 2:
        figure = joint_distribution(frame, present[0], present[1], title=f"{subject} geometry")
        figures.append(_apply_titles(figure, artifact=artifact, x=present[0], y=present[1]))
    else:
        for column in present:
            declared = schema.column(column) if schema is not None else None
            column_label = (declared.label if declared is not None else "") or column
            figure = distribution(frame, column, title=f"{subject}: {column_label}")
            figures.append(_apply_titles(figure, artifact=artifact, x=column))
    return figures or [_empty_figure("Event table carried nothing plottable.")]


def _torsion_plots(frame: pd.DataFrame, *, bin_width_deg: float = 5.0) -> list[Figure]:
    """Return two figures per torsion: its angle density, then angle over time.

    The marginal density alone cannot distinguish "the torsion hopped between
    two rotamers" from "it sat between them"; the trace can, so both ship.
    Panels are ordered by torsion label so the list is deterministic.
    """
    import plotly.graph_objects as go

    if _is_empty(frame) or "angle_deg" not in frame.columns:
        return [_empty_figure("No ligand rotatable-bond dihedrals to plot.")]
    label_column = "torsion_label" if "torsion_label" in frame.columns else "bond_index"
    if label_column not in frame.columns:
        return [_empty_figure("Dihedral table carried no torsion identifier.")]

    nbins = max(int(np.ceil(360.0 / bin_width_deg)), 1)
    angle_title = _column_title("angle_deg", artifact=LigandRotatableBondDihedralsCSVFile)
    figures: list[Figure] = []
    for label in sorted(frame[label_column].dropna().unique(), key=str):
        panel = frame.loc[frame[label_column] == label]
        density = distribution(
            panel,
            "angle_deg",
            bins=nbins,
            range=(-180.0, 180.0),
            density=True,
            title=str(label),
        )
        density.update_layout(height=_PANEL_HEIGHT)
        density.update_xaxes(title_text=angle_title)
        figures.append(density)

        x_col = _x_column(panel) or "frame"
        trace = go.Figure(
            go.Scatter(
                x=panel[x_col],
                y=pd.to_numeric(panel["angle_deg"], errors="coerce"),
                mode="markers",
                marker=dict(size=3),
                name=str(label),
            )
        )
        trace.update_layout(
            title=f"{label} over time",
            xaxis_title=_column_title(x_col, artifact=LigandRotatableBondDihedralsCSVFile),
            yaxis_title=angle_title,
            height=_PANEL_HEIGHT,
            showlegend=False,
            **LAYOUT,
        )
        trace.update_yaxes(range=[-180.0, 180.0])
        figures.append(trace)
    return figures or [_empty_figure("No ligand rotatable-bond dihedrals to plot.")]


def _block_summary_plot(frame: pd.DataFrame, *, artifact: type) -> Figure:
    """Plot per-block means with CI whiskers for a scalar block summary."""
    figure = errorbars(frame, x="block_index", y="block_mean")
    return _apply_titles(figure, artifact=artifact, x="block_index", y="block_mean")


def _rmsf_block_summary_plot(frame: pd.DataFrame) -> Figure:
    """Plot per-residue block means with CI whiskers, in sequence order."""
    ordered = frame.sort_values("resid") if "resid" in frame.columns else frame
    figure = errorbars(ordered, x="resid", y="block_mean")
    figure = _apply_titles(figure, artifact=BindingSiteRMSFBlockSummaryCSVFile, x="resid", y="block_mean")
    figure.update_xaxes(type="category")
    return figure


def _rmsf_plot(frame: pd.DataFrame) -> Figure:
    """Plot per-residue RMSF bars in sequence order.

    Ordered by ``resid``, never by magnitude: sorting a bar chart by value
    scrambles the sequence axis, which is what makes a flexible loop legible as
    a contiguous region rather than a set of unrelated tall bars.
    """
    if _is_empty(frame) or not {"resid", "rmsf_angstrom"}.issubset(frame.columns):
        return _empty_figure("Binding-site RMSF table carried no per-residue RMSF.")
    ordered = frame.sort_values("resid")
    figure = bars(ordered, x="resid", y="rmsf_angstrom", orientation="v")
    return _apply_titles(figure, artifact=BindingSiteRMSFCSVFile, x="resid", y="rmsf_angstrom")


def _contact_occupancy_plot(frame: pd.DataFrame, *, top_n: int = 20) -> Figure:
    """Plot ranked contact occupancy as a horizontal bar chart."""
    if _is_empty(frame) or not {"contact_label", "occupancy_percent"}.issubset(frame.columns):
        return _empty_figure("Contact frequency summary carried no occupancy.")
    ranked = frame.sort_values("occupancy_percent", ascending=True).tail(top_n)
    figure = bars(ranked, x="occupancy_percent", y="contact_label", orientation="h")
    return _apply_titles(figure, artifact=ContactFrequencySummaryCSVFile, x="occupancy_percent", y="contact_label")


def _contact_stability_plot(frame: pd.DataFrame, *, top_n: int = 20) -> Figure:
    """Plot per-block contact occupancy as a contact-by-block heatmap.

    A contact that is present early and gone late reads instantly here and not
    at all in a table of numbers.
    """
    if _is_empty(frame) or not {"contact_label", "block_index", "block_mean"}.issubset(frame.columns):
        return _empty_figure("Contact frequency block summary carried no blocks.")
    ranked = frame.groupby("contact_label")["block_mean"].mean().sort_values(ascending=False).head(top_n)
    selected = frame[frame["contact_label"].isin(ranked.index)]
    figure = heatmap(
        selected,
        index="contact_label",
        columns="block_index",
        values="block_mean",
        zmin=0.0,
        zmax=1.0,
    )
    return _apply_titles(figure, artifact=ContactFrequencyBlockSummaryCSVFile, x="block_index", y="contact_label")


def _trial_summary_plots(frame: pd.DataFrame, *, overlay: Optional[str] = None) -> list[Figure]:
    """Return one overlaid time series per collected metric, metric-sorted.

    ``ScopeTrialSummaryCSV`` is long format across *all* metrics of *all* trials,
    and those metrics have different units, so they cannot share one y-axis.
    One figure per metric, with a trace per trial, is the same decomposition
    ``ScopeTrialReport`` makes.
    """
    if _is_empty(frame) or "metric" not in frame.columns:
        return [_empty_figure("Trial summary carried no metrics.")]
    if overlay is None:
        overlay = next((name for name in ("trial", "lambda", "stage", "env") if name in frame.columns), None)
    figures: list[Figure] = []
    for metric in sorted(str(name) for name in frame["metric"].dropna().unique()):
        figures.append(timeseries(frame[frame["metric"] == metric], overlay=overlay))
    return figures or [_empty_figure("Trial summary carried no metrics.")]


def _trial_stats_plot(frame: pd.DataFrame) -> Figure:
    """Plot each collected metric's mean with its confidence interval."""
    if _is_empty(frame) or not {"metric", "mean"}.issubset(frame.columns):
        return _empty_figure("Trial stats carried no means.")
    ordered = frame.sort_values("metric")
    figure = errorbars(ordered, x="metric", y="mean")
    figure = _apply_titles(figure, artifact=ScopeTrialStatsCSV, x="metric", y="mean")
    figure.update_xaxes(type="category")
    return figure


# ------------------------------------------------- replica-exchange plotters


def _rem_diffusion_plot(frame: pd.DataFrame, *, title: Optional[str] = None) -> Figure:
    """Squared displacement over exchanges, one trace per starting window.

    Routed through :func:`timeseries` by renaming the exchange axis to ``frame``: the
    primitive's x-axis choice is ``time_ps`` if present else ``frame``, and a remlog has
    no ``time_ps``, so the exchange index lands on the x-axis by the ordinary rule rather
    than by a special case.
    """
    if not {"exchange", "start_window", "squared_displacement"} <= set(frame.columns):
        return _empty_figure("REM diffusion table carried no squared-displacement series.")
    tidy = pd.DataFrame(
        {
            "frame": frame["exchange"],
            "metric": "window " + frame["start_window"].astype(str),
            "value": frame["squared_displacement"],
        }
    )
    figure = timeseries(tidy, title=title or "Walker squared displacement")
    figure.update_layout(xaxis_title="Exchange", yaxis_title="Squared displacement")
    return figure


def _rem_occupancy_plot(frame: pd.DataFrame, *, title: Optional[str] = None) -> Figure:
    """Per-starting-window occupancy profiles, stacked as a ridgeline."""
    return ridgeline(
        frame,
        group="start_window",
        x="window",
        y="occupancy_fraction",
        title=title or "Window occupancy by starting window",
    )


def _rem_acceptance_plot(frame: pd.DataFrame, *, min_attempts: int = 10, title: Optional[str] = None) -> Figure:
    """``P(accept | walker, window)`` as a walker x window heatmap.

    Cells with fewer than ``min_attempts`` attempts are blanked rather than drawn: a
    probability off two attempts is noise, and drawing it at full saturation next to one
    off two thousand invites reading structure that is not there.
    """
    if not {"walker", "window", "acceptance_fraction"} <= set(frame.columns):
        return _empty_figure("REM acceptance table carried no acceptance column.")
    working = frame
    if "attempts_count" in working.columns:
        working = working.copy()
        under = working["attempts_count"] < min_attempts
        working.loc[under, "acceptance_fraction"] = float("nan")
    return heatmap(
        working,
        index="walker",
        columns="window",
        values="acceptance_fraction",
        title=title or "Exchange acceptance by walker and window",
        zmin=0.0,
        zmax=1.0,
    )


def _rem_flux_plots(frame: pd.DataFrame) -> list[Figure]:
    """Nearest-neighbor rate constants, then the gross walker flux per boundary.

    Net flux is deliberately not drawn: the walkers are a permutation of the windows at
    every step, so it is identically zero across every boundary.  It stays a detail column
    as a consistency check, not a chart.
    """
    figures: list[Figure] = []
    for column, label in (("k_up_per_attempt", "Upward"), ("k_down_per_attempt", "Downward")):
        if column in frame.columns:
            figure = bars(frame, x="window", y=column, orientation="v", title=f"{label} exchange rate constant")
            figures.append(_apply_titles(figure, artifact=ScopeREMExchangeFluxCSV, x="window", y=column))
    if "gross_flux_per_attempt" in frame.columns:
        figure = bars(
            frame,
            x="window",
            y="gross_flux_per_attempt",
            orientation="v",
            title="Gross walker flux (dips at a bottleneck)",
        )
        figures.append(_apply_titles(figure, artifact=ScopeREMExchangeFluxCSV, x="window", y="gross_flux_per_attempt"))
    return figures or [_empty_figure("REM flux table carried nothing plottable.")]


def _rem_replica_flow_plots(frame: pd.DataFrame) -> list[Figure]:
    """The replica-flow profile, then the window density it suggests.

    ``f_up`` is drawn against the ideal linear profile: the largest gap to linearity is
    the diffusion bottleneck, and without the reference line the curve alone does not say
    where that is.
    """
    figures: list[Figure] = []
    if "f_up_fraction" in frame.columns and "window" in frame.columns:
        figure = bars(frame, x="window", y="f_up_fraction", orientation="v", title="Replica flow f(lambda)")
        ordered = frame.sort_values("window")
        count = len(ordered)
        if count > 1:
            import plotly.graph_objects as go

            figure.add_trace(
                go.Scatter(
                    x=ordered["window"],
                    y=[1.0 - index / (count - 1) for index in range(count)],
                    mode="lines",
                    name="ideal (linear)",
                    line=dict(dash="dash"),
                )
            )
        figures.append(_apply_titles(figure, artifact=ScopeREMReplicaFlowCSV, x="window", y="f_up_fraction"))
    if "optimal_density" in frame.columns:
        figure = bars(
            frame,
            x="window",
            y="optimal_density",
            orientation="v",
            title="Suggested relative window density",
        )
        figures.append(_apply_titles(figure, artifact=ScopeREMReplicaFlowCSV, x="window", y="optimal_density"))
    return figures or [_empty_figure("REM replica-flow table carried nothing plottable.")]


def _rem_round_trip_plot(frame: pd.DataFrame, *, title: Optional[str] = None) -> Figure:
    """Completed round trips per starting window."""
    if "round_trips_count" not in frame.columns:
        return _empty_figure("REM round-trip table carried no count column.")
    figure = bars(frame, x="window", y="round_trips_count", orientation="v", title=title or "Round trips by window")
    return _apply_titles(figure, artifact=ScopeREMRoundTripCSV, x="window", y="round_trips_count")


def _rem_traversal_time_plot(frame: pd.DataFrame, *, title: Optional[str] = None) -> Figure:
    """Distribution of endpoint-to-endpoint traversal durations."""
    if "traversal_time_attempt" not in frame.columns:
        return _empty_figure("REM traversal table carried no duration column.")
    figure = distribution(frame, "traversal_time_attempt", title=title or "Traversal time distribution")
    return _apply_titles(figure, artifact=ScopeREMTraversalTimeCSV, x="traversal_time_attempt")


def _rem_convergence_plot(frame: pd.DataFrame, *, title: Optional[str] = None) -> Figure:
    """``f_up`` per block, overlaid.  Overlapping curves mean a converged run."""
    if not {"block_index", "window", "f_up_fraction"} <= set(frame.columns):
        return _empty_figure("REM convergence table carried no per-block flow profile.")
    tidy = pd.DataFrame(
        {
            "frame": frame["window"],
            "metric": "block " + frame["block_index"].astype(str),
            "value": frame["f_up_fraction"],
        }
    )
    figure = timeseries(tidy, title=title or "Replica flow by block (overlap means converged)")
    figure.update_layout(xaxis_title="Window", yaxis_title="Up-moving fraction (fraction)")
    return figure


def _rem_walker_drift_plot(frame: pd.DataFrame, *, min_residence: int = 10, title: Optional[str] = None) -> Figure:
    """Per-walker net drift as a diverging walker x window heatmap.

    The colour scale is symmetric about zero and set from the **interior** windows only.
    The reflecting endpoints can only drift one way -- window 1 has nowhere to fall to --
    so letting them set the range flattens every interior cell to white, which is exactly
    the structure the plot exists to show.
    """
    if not {"walker", "window", "drift_per_attempt"} <= set(frame.columns):
        return _empty_figure("REM drift table carried no drift column.")
    working = frame
    if "residence_count" in working.columns:
        working = working.copy()
        working.loc[working["residence_count"] < min_residence, "drift_per_attempt"] = float("nan")

    windows = working["window"]
    edges = (windows == windows.min()) | (windows == windows.max())
    interior = working[~edges]
    # Blank the reflecting endpoints rather than merely excluding them from the colour
    # range. Window 1 has nowhere to fall to and the top window nowhere to climb to, so
    # their drift is one-way by construction and carries no information. Scaling to the
    # interior while still *drawing* them leaves them saturated at the extreme colour, which
    # reads as "maximally drifting" rather than "out of range" -- the same mislead the
    # min_attempts blanking exists to avoid (ATTMOS/amberscope#18 review).
    if interior.empty:
        return _empty_figure("REM drift table has no interior windows to compare.")
    # Drop the endpoints outright rather than drawing them clipped. Doing it explicitly
    # here, instead of blanking them and letting `pivot_table` discard all-NaN columns,
    # keeps the omission a decision rather than a side effect -- and the title says so, so
    # a missing first/last column cannot be read as missing data.
    working = interior

    extreme = float(interior["drift_per_attempt"].abs().max())
    extreme = extreme if extreme > 0 else 1.0

    return heatmap(
        working,
        index="walker",
        columns="window",
        values="drift_per_attempt",
        title=title or "Per-walker net drift (reflecting endpoints excluded)",
        colorscale="RdBu",
        zmin=-extreme,
        zmax=extreme,
    )


def _bind(function: Callable[..., Any], **bound: Any) -> Callable[..., Any]:
    """Return ``function`` with ``bound`` applied, keeping its name and docstring.

    ``functools.partial`` would lose ``__name__``, which is what makes a
    :data:`PLOTTERS` entry legible in a traceback and in the coverage guard's
    failure message.
    """

    def _plotter(frame: pd.DataFrame, **kwargs: Any) -> Any:
        return function(frame, **{**bound, **kwargs})

    _plotter.__name__ = function.__name__
    _plotter.__doc__ = function.__doc__
    return _plotter


#: One plot per artifact class, mirroring :data:`SCHEMAS`.
#:
#: Every value takes the artifact's loaded table as its first positional
#: argument and returns a :class:`~plotly.graph_objects.Figure` or a list of
#: them.  Opaque artifacts (PNG, HTML, PDB) are deliberately absent: there is
#: nothing to plot, and :func:`for_artifact` returns ``None`` for them.
PLOTTERS: dict[type, Callable[..., Union[Figure, list[Figure]]]] = {
    # ------------------------------------------------------------ frame-dense
    LigandRMSDDataFile: _bind(_dat_series_plot, artifact=LigandRMSDDataFile),
    ScopeLigandPoseRMSDDataFile: _bind(_dat_series_plot, artifact=ScopeLigandPoseRMSDDataFile),
    ProteinRMSDDataFile: _bind(_dat_series_plot, artifact=ProteinRMSDDataFile),
    BindingSiteRMSDDataFile: _bind(_dat_series_plot, artifact=BindingSiteRMSDDataFile),
    WatpocketCSVFile: _watpocket_plot,
    # ----------------------------------------------------------- event tables
    ProteinLigandHBondCSVFile: _bind(_event_table_plot, artifact=ProteinLigandHBondCSVFile),
    ProteinLigandSaltBridgeCSVFile: _bind(_event_table_plot, artifact=ProteinLigandSaltBridgeCSVFile),
    ProteinLigandWaterBridgeCSVFile: _bind(_event_table_plot, artifact=ProteinLigandWaterBridgeCSVFile),
    LigandRotatableBondDihedralsCSVFile: _torsion_plots,
    ProLIFContactsCSVFile: barcode,
    # ------------------------------------------------------------- reductions
    LigandRMSDBlockSummaryCSVFile: _bind(_block_summary_plot, artifact=LigandRMSDBlockSummaryCSVFile),
    ScopeLigandPoseRMSDBlockSummaryCSVFile: _bind(_block_summary_plot, artifact=ScopeLigandPoseRMSDBlockSummaryCSVFile),
    ProteinRMSDBlockSummaryCSVFile: _bind(_block_summary_plot, artifact=ProteinRMSDBlockSummaryCSVFile),
    BindingSiteRMSDBlockSummaryCSVFile: _bind(_block_summary_plot, artifact=BindingSiteRMSDBlockSummaryCSVFile),
    ProteinLigandHBondBlockSummaryCSVFile: _bind(_block_summary_plot, artifact=ProteinLigandHBondBlockSummaryCSVFile),
    BindingSiteRMSFCSVFile: _rmsf_plot,
    BindingSiteRMSFBlockSummaryCSVFile: _rmsf_block_summary_plot,
    ContactFrequencySummaryCSVFile: _contact_occupancy_plot,
    ContactFrequencyBlockSummaryCSVFile: _contact_stability_plot,
    # ------------------------------------------------------ collected outputs
    ScopeTrialSummaryCSV: _trial_summary_plots,
    ScopeTrialStatsCSV: _trial_stats_plot,
    # --------------------------------------------- replica-exchange diffusion
    # The two wide matrices carry no declared metrics and so need no plotter: they are
    # the raw replay, and every chart below is derived from them by a work node.
    ScopeREMDiffusionCSV: _rem_diffusion_plot,
    ScopeREMOccupancyCSV: _rem_occupancy_plot,
    ScopeREMExchangeAcceptanceCSV: _rem_acceptance_plot,
    ScopeREMExchangeFluxCSV: _rem_flux_plots,
    ScopeREMReplicaFlowCSV: _rem_replica_flow_plots,
    ScopeREMRoundTripCSV: _rem_round_trip_plot,
    ScopeREMTraversalTimeCSV: _rem_traversal_time_plot,
    ScopeREMConvergenceCSV: _rem_convergence_plot,
    ScopeREMWalkerDriftCSV: _rem_walker_drift_plot,
}


def plotter_for(artifact: object) -> Optional[Callable[..., Union[Figure, list[Figure]]]]:
    """Return the plotter registered for ``artifact``, or ``None``.

    Resolution is by ``issubclass`` over :data:`PLOTTERS` in insertion order,
    matching :func:`amberscope.analysis.schema.schema_for`.
    """
    artifact_type = artifact if isinstance(artifact, type) else type(artifact)
    for declared_type, plotter in PLOTTERS.items():
        if issubclass(artifact_type, declared_type):
            return plotter
    return None


# -------------------------------------------------------- path-driven entry API


def _is_opaque(schema: Optional[AnalysisSchema]) -> bool:
    """Return whether a schema describes a non-tabular artifact."""
    return schema is not None and (schema.dialect == DIALECT_OPAQUE or schema.row_scope == ROW_SCOPE_OPAQUE)


def for_artifact(path_or_ref: Any, **kwargs: Any) -> Optional[Union[Figure, list[Figure]]]:
    """Plot whatever analysis output lives at a path, without naming its producer.

    Parameters
    ----------
    path_or_ref : pathlib.Path or str or amberscope.analysis.load.OutputRef
        A file on disk, or a resolved reference from
        :func:`amberscope.analysis.load.discover`.  A bare path is resolved to
        its artifact class by :mod:`amberscope.analysis.load`.
    **kwargs
        Forwarded to the registered plotter -- ``top_n=`` for the contact
        charts, ``bin_width_deg=`` for the torsion panels, and so on.

    Returns
    -------
    plotly.graph_objects.Figure or list of Figure or None
        ``None`` when the artifact is unrecognized, is opaque (a PNG, an HTML
        document, a PDB -- there is nothing to plot), has no registered plotter,
        or is missing or empty on disk.  This function never raises for a
        missing input.

    Examples
    --------
    >>> for_artifact("contact-barcode_sys.png") is None   # doctest: +SKIP
    True
    """
    from amberscope.analysis import load

    # Filename -> artifact class resolution is deliberately *not* re-derived
    # here: `load` already owns it, and two independent resolvers is exactly the
    # drift the output contract exists to remove.
    ref = load.ref_for(path_or_ref)
    if ref is None:
        logger.debug(f"No declared analysis artifact resolves '{path_or_ref}'; nothing to plot.")
        return None

    if _is_opaque(ref.schema):
        logger.debug(f"{ref.artifact_type.__name__} is an opaque artifact; there is no figure to build.")
        return None

    plotter = plotter_for(ref.artifact_type)
    if plotter is None:
        logger.debug(f"No plotter is registered for {ref.artifact_type.__name__}.")
        return None

    frame = load.read_table(ref.path, ref.artifact_type)
    if frame is None or len(frame) == 0:
        logger.debug(f"'{ref.path}' is missing or carried no rows; nothing to plot.")
        return None
    return plotter(frame, **kwargs)


def for_directory(directory: Any) -> dict[str, Figure]:
    """Plot every recognizable analysis output in a directory.

    Parameters
    ----------
    directory : pathlib.Path or str
        A work directory, or any directory holding analysis artifacts.

    Returns
    -------
    dict of str to Figure
        Keyed by artifact class name.  A plotter that returns several figures
        contributes one entry per figure, suffixed ``"[0]"``, ``"[1]"``, ... so
        every key is unique and the ordering is stable.  Artifacts with no
        plotter -- and opaque ones -- are simply absent.
    """
    from amberscope.analysis import load

    figures: dict[str, Figure] = {}
    for ref in load.discover(Path(directory)):
        result = for_artifact(ref)
        if result is None:
            continue
        name = ref.artifact_type.__name__
        if isinstance(result, list):
            for position, figure in enumerate(result):
                figures[f"{name}[{position}]"] = figure
        else:
            figures[name] = result
    return figures
