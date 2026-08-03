"""Trial-aggregation artifacts produced by amberscope's collector and reporter.

These are *new* amberscope classes, so per the amberscope naming rule every
class name starts with ``Scope``, every ``prefix`` starts with ``scope-`` and
every ``tags`` tuple contains ``"scope"``.  The ``ArtifactRegistry`` name and
``(prefix, suffix, tags)`` namespaces are global and flat across
amberstudio + amberscope + ideayacustom, so a collision is an import-time crash.
"""

from amberstudio.artifacts.analysis.csvfile import BaseCSVFile
from amberstudio.artifacts.artifactsdecorators import fileartifact
from amberstudio.artifacts.baseartifact import BaseArtifactFile
from amberstudio.primitives import filepath_t

__all__ = (
    "ScopeTrialSummaryCSV",
    "ScopeTrialStatsCSV",
    "ScopeTrialReportHTML",
)


@fileartifact
class ScopeTrialSummaryCSV(BaseCSVFile):
    """Long-format per-trial analysis series.

    One row per observation with the columns
    ``env,trial,stage,lambda,metric,frame,time_ps,value``.
    """

    prefix: str = "scope-trial-summary"
    suffix: str = ".csv"
    tags: tuple[str, ...] = ("scope", "trial", "summary")

    def __init__(self, filepath: filepath_t, *args, **kwargs) -> None:
        super().__init__(filepath, *args, prefix=self.prefix, suffix=self.suffix, **kwargs)


@fileartifact
class ScopeTrialStatsCSV(BaseCSVFile):
    """Per-(trial, metric) mean/std/confidence interval plus trial-to-trial spread."""

    prefix: str = "scope-trial-stats"
    suffix: str = ".csv"
    tags: tuple[str, ...] = ("scope", "trial", "stats")

    def __init__(self, filepath: filepath_t, *args, **kwargs) -> None:
        super().__init__(filepath, *args, prefix=self.prefix, suffix=self.suffix, **kwargs)


@fileartifact
class ScopeTrialReportHTML(BaseArtifactFile):
    """Self-contained plotly HTML report with per-metric trial-overlay traces."""

    prefix: str = "scope-trial-report"
    suffix: str = ".html"
    tags: tuple[str, ...] = ("scope", "trial", "report", "html")

    def __init__(self, filepath: filepath_t, *args, **kwargs) -> None:
        super().__init__(filepath, *args, prefix=self.prefix, suffix=self.suffix, **kwargs)
