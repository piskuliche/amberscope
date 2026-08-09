"""Replica-exchange walker-diffusion artifacts.

Outputs of the ``ScopeREM*`` work nodes, which read an Amber ``Remlog`` and replay its
accepted swaps into per-walker position trajectories (see
:mod:`amberscope.analysis.rem`).

**Their axis is the exchange attempt, not the MD frame.**  That is the single most
important thing about this family, and it is why every tabular class here is declared
``ROW_SCOPE_REDUCTION`` rather than ``ROW_SCOPE_FRAME``: a remlog carries no trajectory
frames, so these tables have no ``frame``/``time_ps`` pair and must never reach
:class:`~amberscope.worknodes.trialcollect.ScopeTrialCollector`, whose frame axis is built
from frame-dense MD sources.  Densifying an exchange-indexed count against MD frames would
silently produce a number that means nothing.

These are all *new* amberscope classes, so the naming rule applies in full: the class name
starts with ``Scope``, the ``prefix`` starts with ``scope-``, and ``tags`` contains
``"scope"``.  The ``ArtifactRegistry`` name namespace and its ``(prefix, suffix, tags)``
namespace are global and flat across amberstudio + amberscope + ideayacustom, so a
collision is an import-time crash rather than a warning.
"""

from amberstudio.artifacts.analysis.csvfile import BaseCSVFile
from amberstudio.artifacts.analysis.misc import BaseJSONFile
from amberstudio.artifacts.artifactsdecorators import fileartifact
from amberstudio.artifacts.baseartifact import BaseArtifactFile
from amberstudio.primitives import filepath_t

__all__ = (
    "ScopeREMWalkerTrajectoryCSV",
    "ScopeREMAcceptanceMatrixCSV",
    "ScopeREMDiffusionCSV",
    "ScopeREMOccupancyCSV",
    "ScopeREMExchangeAcceptanceCSV",
    "ScopeREMExchangeFluxCSV",
    "ScopeREMReplicaFlowCSV",
    "ScopeREMRoundTripCSV",
    "ScopeREMTraversalTimeCSV",
    "ScopeREMConvergenceCSV",
    "ScopeREMWalkerDriftCSV",
    "ScopeREMSummaryJSON",
    "ScopeREMReportHTML",
)


@fileartifact
class ScopeREMWalkerTrajectoryCSV(BaseCSVFile):
    """Replayed walker positions: one row per exchange, one column per walker.

    A wide integer matrix whose entry ``[t, k]`` is the 1-based window occupied at exchange
    ``t`` by the walker that started in window ``k + 1``.  Deliberately wide rather than
    long: the walker count is the ladder size, so the wide form is the compact one, and it
    is what every downstream ``ScopeREM*`` node consumes.
    """

    prefix: str = "scope-rem-walker-trajectory"
    suffix: str = ".csv"
    tags: tuple[str, ...] = ("scope", "rem", "trajectory")

    def __init__(self, filepath: filepath_t, *args, **kwargs) -> None:
        super().__init__(filepath, *args, prefix=self.prefix, suffix=self.suffix, **kwargs)


@fileartifact
class ScopeREMAcceptanceMatrixCSV(BaseCSVFile):
    """Per-window exchange outcomes: one row per exchange, one column per window.

    Entry ``[i, w]`` is ``1``/``0`` for an accepted/rejected attempt, and empty when that
    window made no attempt in that block.  Row ``i`` aligns with the **pre-swap** occupancy
    in :class:`ScopeREMWalkerTrajectoryCSV` row ``i``.
    """

    prefix: str = "scope-rem-acceptance-matrix"
    suffix: str = ".csv"
    tags: tuple[str, ...] = ("scope", "rem", "acceptance")

    def __init__(self, filepath: filepath_t, *args, **kwargs) -> None:
        super().__init__(filepath, *args, prefix=self.prefix, suffix=self.suffix, **kwargs)


@fileartifact
class ScopeREMDiffusionCSV(BaseCSVFile):
    """Squared displacement from each walker's starting window, over exchanges."""

    prefix: str = "scope-rem-diffusion"
    suffix: str = ".csv"
    tags: tuple[str, ...] = ("scope", "rem", "diffusion")

    def __init__(self, filepath: filepath_t, *args, **kwargs) -> None:
        super().__init__(filepath, *args, prefix=self.prefix, suffix=self.suffix, **kwargs)


@fileartifact
class ScopeREMOccupancyCSV(BaseCSVFile):
    """Window-occupancy distribution for each starting window."""

    prefix: str = "scope-rem-occupancy"
    suffix: str = ".csv"
    tags: tuple[str, ...] = ("scope", "rem", "occupancy")

    def __init__(self, filepath: filepath_t, *args, **kwargs) -> None:
        super().__init__(filepath, *args, prefix=self.prefix, suffix=self.suffix, **kwargs)


@fileartifact
class ScopeREMExchangeAcceptanceCSV(BaseCSVFile):
    """Conditional acceptance ``P(accept | walker, window)`` with its attempt counts.

    ``attempts_count`` is carried beside the probability because a cell backed by two
    attempts and one backed by two thousand are not the same evidence, and the plot greys
    out the under-sampled ones.
    """

    prefix: str = "scope-rem-exchange-acceptance"
    suffix: str = ".csv"
    tags: tuple[str, ...] = ("scope", "rem", "acceptance")

    def __init__(self, filepath: filepath_t, *args, **kwargs) -> None:
        super().__init__(filepath, *args, prefix=self.prefix, suffix=self.suffix, **kwargs)


@fileartifact
class ScopeREMExchangeFluxCSV(BaseCSVFile):
    """Per-window rate constants and per-boundary walker flux.

    Boundary-indexed quantities are stored at their **lower** window and left blank for the
    top window, following the upstream per-window table.  ``k_up`` is blank at the top
    window and ``k_down`` at the bottom: there is no boundary beyond either end.
    """

    prefix: str = "scope-rem-exchange-flux"
    suffix: str = ".csv"
    tags: tuple[str, ...] = ("scope", "rem", "flux")

    def __init__(self, filepath: filepath_t, *args, **kwargs) -> None:
        super().__init__(filepath, *args, prefix=self.prefix, suffix=self.suffix, **kwargs)


@fileartifact
class ScopeREMReplicaFlowCSV(BaseCSVFile):
    """Trebst-Troyer replica flow and the suggested window-density reweighting.

    ``f_up_fraction`` should fall monotonically from 1 to 0 across the ladder; the boundary
    with the largest local drop is the diffusion bottleneck, and ``optimal_density`` peaks
    where windows should be added.
    """

    prefix: str = "scope-rem-replica-flow"
    suffix: str = ".csv"
    tags: tuple[str, ...] = ("scope", "rem", "replica-flow")

    def __init__(self, filepath: filepath_t, *args, **kwargs) -> None:
        super().__init__(filepath, *args, prefix=self.prefix, suffix=self.suffix, **kwargs)


@fileartifact
class ScopeREMRoundTripCSV(BaseCSVFile):
    """Completed end-to-end round trips, per starting window."""

    prefix: str = "scope-rem-round-trip"
    suffix: str = ".csv"
    tags: tuple[str, ...] = ("scope", "rem", "round-trip")

    def __init__(self, filepath: filepath_t, *args, **kwargs) -> None:
        super().__init__(filepath, *args, prefix=self.prefix, suffix=self.suffix, **kwargs)


@fileartifact
class ScopeREMTraversalTimeCSV(BaseCSVFile):
    """Endpoint-to-endpoint traversal durations, pooled over walkers.

    One row per traversal, not per window -- a full round trip spans two of them.  Kept
    apart from :class:`ScopeREMRoundTripCSV` because the two are indexed differently and
    merging them would mean padding one with blanks.
    """

    prefix: str = "scope-rem-traversal-time"
    suffix: str = ".csv"
    tags: tuple[str, ...] = ("scope", "rem", "traversal")

    def __init__(self, filepath: filepath_t, *args, **kwargs) -> None:
        super().__init__(filepath, *args, prefix=self.prefix, suffix=self.suffix, **kwargs)


@fileartifact
class ScopeREMConvergenceCSV(BaseCSVFile):
    """Replica flow recomputed on contiguous blocks, as a stationarity check.

    Overlapping ``f_up_fraction`` curves across blocks indicate a converged, steady-state
    run.  Direction labels reset at each block boundary, so early exchanges in a block are
    unlabeled and the first block is not directly comparable to a whole-run profile.
    """

    prefix: str = "scope-rem-convergence"
    suffix: str = ".csv"
    tags: tuple[str, ...] = ("scope", "rem", "convergence")

    def __init__(self, filepath: filepath_t, *args, **kwargs) -> None:
        super().__init__(filepath, *args, prefix=self.prefix, suffix=self.suffix, **kwargs)


@fileartifact
class ScopeREMWalkerDriftCSV(BaseCSVFile):
    """Per-``(walker, window)`` rate constants and their difference, the net drift.

    Unlike the acceptance table this exposes each walker's *directional* kinetics: a
    bottleneck shows up as a wall of negative drift where walkers get pushed back.
    """

    prefix: str = "scope-rem-walker-drift"
    suffix: str = ".csv"
    tags: tuple[str, ...] = ("scope", "rem", "drift")

    def __init__(self, filepath: filepath_t, *args, **kwargs) -> None:
        super().__init__(filepath, *args, prefix=self.prefix, suffix=self.suffix, **kwargs)


@fileartifact
class ScopeREMSummaryJSON(BaseJSONFile):
    """Headline replica-exchange metrics as a nested JSON document.

    Opaque by declaration: the contract forbids an opaque schema from carrying columns or
    metrics, so the tabular content lives in the per-window CSVs and this file is the
    at-a-glance summary.  ``NaN`` values -- rate constants at the endpoints, for instance --
    serialize as ``null`` rather than as a token no JSON reader accepts.
    """

    prefix: str = "scope-rem-summary"
    suffix: str = ".json"
    tags: tuple[str, ...] = ("scope", "rem", "summary")

    def __init__(self, filepath: filepath_t, *args, **kwargs) -> None:
        super().__init__(filepath, *args, prefix=self.prefix, suffix=self.suffix, **kwargs)


@fileartifact
class ScopeREMReportHTML(BaseArtifactFile):
    """Self-contained plotly dashboard of the replica-exchange diagnostics.

    Per *target*, not per ``(target, window)``: a remlog describes one whole ``LambdaMDRun``,
    so unlike ``AnalysisReportHTML`` there is nothing window-specific to separate.
    """

    prefix: str = "scope-rem-report"
    suffix: str = ".html"
    tags: tuple[str, ...] = ("scope", "rem", "report", "html")

    def __init__(self, filepath: filepath_t, *args, **kwargs) -> None:
        super().__init__(filepath, *args, prefix=self.prefix, suffix=self.suffix, **kwargs)
