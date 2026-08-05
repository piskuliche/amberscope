"""Declarative description of what analysis outputs contain, shared by consumers.

This subpackage deliberately sits **outside** ``amberscope.artifacts``: that
package star-imports its submodules, and :mod:`amberscope.analysis.schema`
imports artifact classes, so nesting it there would create an import cycle.

It contains no work nodes and produces no files.  It is the source of truth two
independent consumers read:

* :class:`~amberscope.worknodes.trialcollect.ScopeTrialCollector` -- which
  columns become trial metrics, and how they densify onto the frame axis.
* :class:`~amberscope.worknodes.analysis.report.AnalysisHTMLReport` and
  :class:`~amberscope.worknodes.trialreport.ScopeTrialReport` -- titles, axis
  labels and units.
"""

from .frames import (
    FRAME_COLUMNS,
    densify_counts,
    densify_values,
    frame_index,
    read_frame_source,
    union_frame_index,
)
from .schema import (
    PER_FRAME_COUNT,
    PER_FRAME_MEAN,
    PER_FRAME_VALUE,
    ROW_SCOPE_EVENT,
    ROW_SCOPE_FRAME,
    ROW_SCOPE_REDUCTION,
    SCHEMAS,
    AnalysisSchema,
    Metric,
    collectable_metrics,
    metric_name,
    schema_for,
)

__all__ = (
    "AnalysisSchema",
    "FRAME_COLUMNS",
    "Metric",
    "PER_FRAME_COUNT",
    "PER_FRAME_MEAN",
    "PER_FRAME_VALUE",
    "ROW_SCOPE_EVENT",
    "ROW_SCOPE_FRAME",
    "ROW_SCOPE_REDUCTION",
    "SCHEMAS",
    "collectable_metrics",
    "densify_counts",
    "densify_values",
    "frame_index",
    "metric_name",
    "read_frame_source",
    "schema_for",
    "union_frame_index",
)
