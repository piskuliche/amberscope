# Diagnose the replica-exchange ladder

**Goal:** find out whether your Hamiltonian replica-exchange ladder is actually mixing.

## The question this answers

A run can produce perfectly clean RMSD, contact and H-bond analysis while the λ ladder has a
diffusion bottleneck that quietly invalidates the free energy. Every per-window trajectory looks
fine, because each *is* fine — what failed is the exchange between them, and no trajectory analysis
can see it.

`AnalysisSpec.rem()` reads the remlog instead: it replays the accepted swaps into per-walker
position trajectories and derives eleven diagnostics from them — squared displacement, occupancy,
conditional acceptance, per-window flux and rate constants, Trebst-Troyer replica flow, round trips
and traversal times, a per-block stationarity check, walker drift, a summary JSON, and an HTML
dashboard.

## Inject

```python
from amberstudio.flows import FlowABFEProduction
from amberscope.injection import AnalysisSpec, inject_analysis
from amberscope.injection import exchange_trials

flow = FlowABFEProduction(
    name="abfe",
    end_trial_complex=4,
    end_trial_binder=2,
    heating_restraint_mask=":1-10",
)

result = inject_analysis(
    flow,
    AnalysisSpec.rem(),
    select=exchange_trials,
    collect=False,
    report=False,
)
```

```
Analysis nodes:  66     (6 exchanging targets × 11)
Slices:          0
Total new nodes: 66
Collector:       None
Reporter:        None
```

Three arguments deserve explanation.

`select=exchange_trials`
: `LambdaMDRun` only writes a remlog when `exchange=True`, so pointing `.rem()` at a non-exchange
  trial would create eleven nodes whose only input never arrives. `exchange_trials` is
  `production_trials` narrowed to the targets that actually exchange. (The shipped
  `FlowABFEProduction` builds its production trials with exchange on, so here it selects all six.)

`collect=False, report=False`
: There is nothing for the trial collector to collect — see below — so asking for one would only
  build a funnel that starves. If you are injecting REM *alongside* trajectory analysis in one
  call, leave both at their defaults; they apply to the trajectory side.

## Two ways this preset differs from every other one

```{admonition} It attaches to the target, not to a `ScopeStateSlice`
:class: important

Its input is `Remlog`, which the slice does not forward — so `.rem()` factories are marked
`@attaches_to_target` and wire directly after the `LambdaMDRun`. The one-predecessor invariant
still holds; the predecessor is just the target itself.

Because a remlog describes one whole `LambdaMDRun`, the nodes are built **once per target**, not
once per `(target, window)`. **Changing `states=` does not change the REM node count at all** —
`("first",)`, `("first", "last")` and `("first", "last", 0.5)` all give the same 66 nodes and zero
slices. A target whose only kept factories are target-attached gets no slice.
```

```{admonition} Its outputs are exchange-indexed, and excluded from the trial collector BY DESIGN
:class: warning

A remlog has no trajectory frames. Its axis is the **exchange attempt**. So every tabular
`ScopeREM*` artifact is declared `ROW_SCOPE_REDUCTION`, carries no `frame`/`time_ps` pair, and is
absent from `ScopeTrialCollector`'s input types. REM metrics never appear in
`ScopeTrialSummaryCSV`.

That reads like an oversight and is not. `ScopeTrialCollector` builds a frame axis from frame-dense
MD sources and left-merges counts onto it; doing that to an exchange-indexed count yields a number
that means nothing — not an error, a **wrong answer**. This is the single thing a future
contributor is most likely to "fix". Don't.

Read the REM tables directly, or read the `ScopeREMReportHTML` dashboard.
```

Note also that `ScopeREMReport` is a separate terminal rather than extra cards on
`AnalysisHTMLReport`: that report is built per `(target, window)`, so feeding one REM node into
every window's report would give it N successors and print the same diagnostic N times.

## Environment gating does not apply

REM factories carry **no** capability requirements, deliberately: a ladder is worth diagnosing on a
binder leg exactly as much as on a complex one, and the capability vocabulary
(`protein`/`ligand`/`water`) has nothing to say about exchange. `result.skipped` is empty, and both
binder targets get their full eleven nodes.

## The two knobs

```python
spec = AnalysisSpec.rem(rem_exchange_interval=2.0, rem_blocks=4)
```

`rem_exchange_interval` (default `1.0`)
: Physical time between exchange attempts. Left at `1.0`, every rate constant is **per exchange
  attempt**; pass the real interval in picoseconds to get rates per picosecond. It is a parameter
  rather than something the node discovers because the interval is derivable from the mdin
  `numexchg`/`nstlim`, which `LambdaMDRun` knows but does not stamp on the `Remlog`. Must be `> 0`.

`rem_blocks` (default `2`)
: How many contiguous blocks the convergence check splits the run into. Direction labels reset at
  each block boundary, so the earliest exchanges in every block are unlabeled — more blocks means
  noisier profiles. Must be `>= 2`.

## Combining with trajectory analysis

`.rem()` is deliberately **not** part of `.default()`: a default ABFE production run already adds
72 nodes, and this puts 11 more on every target. When you do want both, compose them and use the
narrower selector:

```python
inject_analysis(
    flow,
    AnalysisSpec.default() | AnalysisSpec.rem(),
    select=exchange_trials,
)
```

Here `collect`/`report` should stay at their defaults — the trajectory side has plenty to collect.

## Next

- {doc}`../injection` — the `.rem()` section, with the full node breakdown
- {doc}`after-the-fact` — `scopererun --analysis rem` over an archived backup, which is the usual
  way this gets run
- **Dev Guide** > `python/worknodes` — the eleven node classes and what each one computes

---

*Every snippet and number on this page is pinned by `tests/docs/test_tutorial_rem.py`.*
