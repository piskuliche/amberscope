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
    """Every collected observation of a system, one row each, in long format.

    Written once per system by
    :class:`~amberscope.worknodes.trialcollect.ScopeTrialCollector` as
    ``scope-trial-summary_<sysname>.csv``, funnelling in every analysis node the
    injector attached.  Its header is pinned by
    :data:`amberscope.worknodes.trialcollect.SUMMARY_HEADER`.

    **Every series in it is dense per frame.**  A frame in which no event occurred
    contributes ``0``, not nothing -- which is the property that keeps the trial
    averages honest, and the single most likely thing a refactor breaks.  Magnitudes
    (H-bond distances, angles) are deliberately *not* here: they are undefined on a
    frame with no event, so a mean over them would answer "given an event exists".
    They stay in the raw event tables as detail columns.

    Replica-exchange metrics are absent by design: their axis is the exchange attempt,
    not the MD frame.

    :data:`amberscope.analysis.schema.SCHEMAS` is the authority on which source columns
    become observables here.
    """

    prefix: str = "scope-trial-summary"
    suffix: str = ".csv"
    tags: tuple[str, ...] = ("scope", "trial", "summary")

    def __init__(self, filepath: filepath_t, *args, **kwargs) -> None:
        super().__init__(filepath, *args, prefix=self.prefix, suffix=self.suffix, **kwargs)


@fileartifact
class ScopeTrialStatsCSV(BaseCSVFile):
    """Aggregate statistics over the long-format summary, one row per group.

    Written alongside :class:`ScopeTrialSummaryCSV` by
    :class:`~amberscope.worknodes.trialcollect.ScopeTrialCollector` as
    ``scope-trial-stats_<sysname>.csv``; header pinned by
    :data:`amberscope.worknodes.trialcollect.STATS_HEADER`.  Per ``(env, trial, stage,
    lambda, metric)`` it carries the mean, standard deviation, standard error and
    confidence interval, plus the trial-to-trial spread that says whether the replicas
    agree with each other.

    ``n`` counts **frames**, not events.  Before ATTMOS/amberscope#7 it counted event
    rows, so a mean was weighted by how many events a frame happened to contain and was
    taken only over frames that had at least one; means and CIs for event-derived
    metrics are correspondingly lower now, and that drop is the bug being fixed.

    Because a ligand label rides in the ``metric`` name rather than in the trial key,
    two ligands of a dual-topology edge land in separate groups here without any
    special-casing.
    """

    prefix: str = "scope-trial-stats"
    suffix: str = ".csv"
    tags: tuple[str, ...] = ("scope", "trial", "stats")

    def __init__(self, filepath: filepath_t, *args, **kwargs) -> None:
        super().__init__(filepath, *args, prefix=self.prefix, suffix=self.suffix, **kwargs)


@fileartifact
class ScopeTrialReportHTML(BaseArtifactFile):
    """The cross-trial overlay report: one plot per metric, one trace per trial.

    Written by :class:`~amberscope.worknodes.trialreport.ScopeTrialReport` as
    ``scope-trial-report.html``, over every system's :class:`ScopeTrialSummaryCSV` in
    one batch.  Plot titles and axis units come from
    :data:`amberscope.analysis.schema.SCHEMAS` rather than from the raw metric names, so
    the labels cannot drift from what the collector emitted.  The plotly bundle is
    inlined, so the file is readable with no network.

    **Degradation contract:** a batch starved of ``ScopeTrialSummaryCSV`` inputs logs an
    error and writes a valid, explicitly empty report rather than raising.  This node
    sits at the finish line of a long free-energy run, after all the science is already
    computed; raising here would tear down ``pipeline.launch()`` and lose the run
    outputs to a reporting failure.
    """

    prefix: str = "scope-trial-report"
    suffix: str = ".html"
    tags: tuple[str, ...] = ("scope", "trial", "report", "html")

    def __init__(self, filepath: filepath_t, *args, **kwargs) -> None:
        super().__init__(filepath, *args, prefix=self.prefix, suffix=self.suffix, **kwargs)
