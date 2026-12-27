# Quickstart

This page walks through the shortest path to using `amberscope`: building a flow, running analysis injection, and examining the result.

## Setup

Import the key classes and create a flow:

```python
import amberscope
from amberstudio.flows import FlowABFEProduction
from amberscope.injection import AnalysisSpec, inject_analysis, production_trials

# Build a flow with 4 complex + 2 binder production trials
flow = FlowABFEProduction(
    name="abfe",
    heating_restraint_mask=":1-10",
    end_trial_complex=4,
    end_trial_binder=2
)
```

## Inject analysis

Attach an RMSD analysis chain to all production trials:

```python
# Inject RMSD analysis for the first and last alchemical windows
result = inject_analysis(
    flow,
    AnalysisSpec.rmsd(),
    select=production_trials,
    states=("first", "last"),
)
```

The `inject_analysis()` function:
- Selects which MD or lambda nodes to attach analysis to (via `select=production_trials`)
- Creates one `ScopeStateSlice` adapter per alchemical target and window (since `states=("first", "last")`)
- Wires RMSD nodes from the spec factories
- Adds a trial collector and reporter
- Returns an `InjectionResult` carrying all created nodes and their provenance

## Inspect the result

```python
print(f"Targets: {len(result.targets)}")
print(f"Slices: {len(result.slices)}")
print(f"Analysis nodes: {len(result.analysis_nodes)}")
print(f"Collector: {result.collector}")
print(f"Reporter: {result.reporter}")
print(f"Total new nodes: {len(result.created_nodes)}")

# Access the provenance mapping
for node_id, trial_key in result.provenance.items():
    print(f"{node_id}: env={trial_key['env']}, trial={trial_key['trial']}")
```

Expected output:

```
Targets: 6
Slices: 12
Analysis nodes: 36
Collector: <ScopeTrialCollector ...>
Reporter: <ScopeTrialReport ...>
Total new nodes: 50
```

The math: 6 production trials (4 complex + 2 binder) × 2 windows (first, last) = 12 slices.
`AnalysisSpec.rmsd()` has 4 factories — ligand, ligand pose, protein, and binding-site RMSD — but
only the ligand one survives on the **binder** leg, which is ligand-only and has no protein to align
to (`enforce_env=True`, the default, gates the other three out). So the analysis nodes are
`4 × 2 × 4 + 2 × 2 × 1 = 36`, and the total is `12 slices + 36 analysis + 1 collector + 1 reporter
= 50`.

The gated factories are not lost silently — each one is listed in `result.skipped` as a
`(target_id, factory_name, missing_capabilities)` triple.

## Composing specs

Specs compose with `|` to build more complex analysis chains:

```python
# RMSD + contacts + hydrogen bonds
spec = (
    AnalysisSpec.rmsd()
    | AnalysisSpec.contacts()
    | AnalysisSpec.hbonds()
)

result = inject_analysis(
    flow,
    spec,
    select=production_trials,
    states=("first", "last"),
)
```

The left-hand spec's parameters win on conflict. See {doc}`injection` for all available presets and how to customize them.

## Key constraints

Mind these invariants when designing your analysis:

1. **One analysis chain per (target, window).** Two `ScopeStateSlice` nodes feeding one analysis node both emit the same trajectory artifact and trip the scheduler's ancestor-collision guard.

2. **Window count drives node explosion.** A default `FlowABFEProduction` (6 production trials) with `states=("first", "last")` (2 windows) and `AnalysisSpec.default()` (6 factories + 2 derived) = `4 × 2 × (1 slice + 6 analysis + 2 derived) + 2 × 2 × (1 slice + 1 analysis) = 80` new nodes plus collector and reporter (the binder leg keeps only the ligand RMSD). Keep your spec and state list lean, and narrow `select=` when needed.

3. **Matched amberstudio version required.** An old amberstudio that still defines `ProteinLigandContacts` et al. crashes at import time when installed alongside amberscope, because class-name and artifact-prefix namespaces are global and flat. Always use a matched pair.

## Next steps

Start with the tutorial for your method -- each one is a short, task-oriented walkthrough whose
snippets and node counts are pinned by a test:

- {doc}`tutorials/inject-abfe` -- the full ABFE walkthrough, and where the shared vocabulary
  (targets, windows, slices, gating, `InjectionResult`) is introduced
- {doc}`tutorials/inject-rbfe` -- dual-topology RBFE: two ligands in one box
- {doc}`tutorials/inject-cbfe` -- CBFE: three legs, two environments
- {doc}`tutorials/rem-diagnostics` -- is the lambda ladder actually mixing?
- {doc}`tutorials/after-the-fact` -- analysing a run that has already finished

Then the reference pages:

- {doc}`injection` -- deep dive into `ScopeStateSlice`, `AnalysisSpec` presets, and the wiring rules
- {doc}`flows` -- preset flows and how to list them
- {doc}`rerun` -- the `scopererun` command in full
- **Dev Guide** > `worknodes` -- all available worknodes and their input/output contracts
- **Dev Guide** > `artifacts` -- artifact class reference
