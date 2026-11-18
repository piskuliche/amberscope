"""Declarative description of what analysis outputs contain, shared by consumers.

This subpackage deliberately sits **outside** ``amberscope.artifacts``: that
package star-imports its submodules, and :mod:`amberscope.analysis.schema`
imports artifact classes, so nesting it there would create an import cycle.

It defines no work nodes.  It is the package's public analysis API, in four
layers, each built on the one above it:

:mod:`~amberscope.analysis.schema`
    What an output *contains* -- row scope, dialect, columns, units, metrics.
    ``SCHEMAS`` is the only place that decides what is an observable.
:mod:`~amberscope.analysis.frames`
    The frame axis, and the densify primitives that keep counts honest.
:mod:`~amberscope.analysis.load`
    Reading.  :func:`~amberscope.analysis.load.read_series` returns the same
    ``frame | time_ps | metric | value`` frame for every producer, which is what
    makes "a timeseries" mean one thing across the package.
:mod:`~amberscope.analysis.plot`
    Drawing.  Returns ``plotly`` figures, never HTML, so a caller who wants
    their own styling can stop at the figure.
:mod:`~amberscope.analysis.manifest`
    Describing, for consumers that are not Python.
:mod:`~amberscope.analysis.rem`
    Replica-exchange walker-diffusion numerics, vendored from REMAnalysis.  Sits apart from
    the four layers above: its axis is the *exchange attempt*, not the MD frame, so nothing
    it produces flows through ``read_series`` or the trial collector.

The internal consumers read from here rather than re-deriving:
:class:`~amberscope.worknodes.trialcollect.ScopeTrialCollector` for metrics and
densification, :class:`~amberscope.worknodes.analysis.report.AnalysisHTMLReport`
and :class:`~amberscope.worknodes.trialreport.ScopeTrialReport` for figures,
titles and units.

Examples
--------
>>> from amberscope.analysis import load, plot
>>> series = load.read_series("run/sysA", metric="protein-ligand-hbonds:count")
>>> plot.timeseries(series).write_image("hbonds.png")
"""

from . import archive, load, manifest, plot, rem
from .archive import extract_results_h5, read_results_h5, results_h5_attrs
from .frames import (
    DAT_VALUE_COLUMN,
    FRAME_COLUMNS,
    densify_counts,
    densify_values,
    frame_index,
    read_frame_source,
    union_frame_index,
)
from .load import (
    MANIFEST_GLOB,
    SERIES_COLUMNS,
    OutputRef,
    discover,
    read_detail,
    read_directory,
    read_series,
    read_table,
    ref_for,
)
from .manifest import MANIFEST_VERSION, manifest_name, read_manifest, write_manifest
from .plot import (
    BUNDLE_CDN,
    BUNDLE_INLINE,
    LAYOUT,
    PLOTTERS,
    PlotlyBundle,
    barcode,
    bars,
    distribution,
    errorbars,
    figure_html,
    for_artifact,
    for_directory,
    heatmap,
    joint_distribution,
    plotter_for,
    ridgeline,
    timeseries,
)
from .schema import (
    DIALECT_CSV,
    DIALECT_OPAQUE,
    DIALECT_PROLIF_WIDE,
    DIALECT_WHITESPACE_DAT,
    DIALECT_WIDE_MATRIX,
    DIALECTS,
    PER_FRAME_COUNT,
    PER_FRAME_MEAN,
    PER_FRAME_VALUE,
    ROLE_AXIS,
    ROLE_DETAIL,
    ROLE_IDENTIFIER,
    ROLE_METRIC,
    ROLES,
    ROW_SCOPE_EVENT,
    ROW_SCOPE_FRAME,
    ROW_SCOPE_OPAQUE,
    ROW_SCOPE_REDUCTION,
    SCHEMAS,
    UNIT_VOCABULARY,
    AnalysisSchema,
    Column,
    Metric,
    analysis_label_for,
    axis_title_for,
    collectable_metrics,
    column_for,
    label_for,
    labeled_prefix,
    metric_name,
    schema_for,
    split_labeled_metric,
)

__all__ = (
    # -- submodules, so `from amberscope.analysis import load, plot` works
    "load",
    "manifest",
    "plot",
    "rem",
    # -- schema: what an output contains
    "AnalysisSchema",
    "Column",
    "DIALECT_CSV",
    "DIALECT_OPAQUE",
    "DIALECT_PROLIF_WIDE",
    "DIALECT_WHITESPACE_DAT",
    "DIALECT_WIDE_MATRIX",
    "DIALECTS",
    "FRAME_COLUMNS",
    "Metric",
    "PER_FRAME_COUNT",
    "PER_FRAME_MEAN",
    "PER_FRAME_VALUE",
    "ROLE_AXIS",
    "ROLE_DETAIL",
    "ROLE_IDENTIFIER",
    "ROLE_METRIC",
    "ROLES",
    "ROW_SCOPE_EVENT",
    "ROW_SCOPE_FRAME",
    "ROW_SCOPE_OPAQUE",
    "ROW_SCOPE_REDUCTION",
    "SCHEMAS",
    "UNIT_VOCABULARY",
    "axis_title_for",
    "collectable_metrics",
    "column_for",
    "label_for",
    "analysis_label_for",
    "labeled_prefix",
    "metric_name",
    "schema_for",
    "split_labeled_metric",
    # -- frames: the frame axis and the densify primitives
    "DAT_VALUE_COLUMN",
    "densify_counts",
    "densify_values",
    "frame_index",
    "read_frame_source",
    "union_frame_index",
    # -- load: the canonical readers
    "MANIFEST_GLOB",
    "OutputRef",
    "SERIES_COLUMNS",
    "discover",
    "read_detail",
    "read_directory",
    "read_series",
    "read_table",
    "ref_for",
    # -- plot: figures, never HTML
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
    # -- manifest: describing outputs for non-Python consumers
    "MANIFEST_VERSION",
    "manifest_name",
    "read_manifest",
    "write_manifest",
    # -- archive: amberscope's results embedded in amberstudio's .h5 archive
    "extract_results_h5",
    "read_results_h5",
    "results_h5_attrs",
)
