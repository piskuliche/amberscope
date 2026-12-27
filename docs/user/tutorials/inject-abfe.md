# Inject analysis into an ABFE run

**Goal:** take a standard absolute-binding-free-energy production flow and attach a full analysis
subgraph to every production trial, at the first and last λ windows.

This is the page that introduces the shared vocabulary — targets, windows, slices, environment
gating, the `InjectionResult`. The other tutorials assume it.

## Build the flow

Nothing amberscope-specific yet: this is an ordinary
{py:class}`~amberstudio.flows.FlowABFEProduction`.

```python
from amberstudio.flows import FlowABFEProduction

flow = FlowABFEProduction(
    name="abfe",
    end_trial_complex=4,
    end_trial_binder=2,
    heating_restraint_mask=":1-10",
)
```

Four complex-leg production trials and two binder-leg ones: **six targets** in total.

## Inject the analysis

```python
from amberscope.injection import AnalysisSpec, inject_analysis, production_trials

result = inject_analysis(
    flow,
    AnalysisSpec.default() | AnalysisSpec.report(),
    select=production_trials,
    states=("first", "last"),
)
```

Three arguments carry the meaning:

`select=production_trials`
: Which nodes to attach to. `production_trials` finds the *production* `LambdaMDRun` nodes and
  skips the heating and equilibration ones — it reads trial identity off the live node instance
  first, falling back to the `t{n}_{leg}_{flow}` id pattern.

`AnalysisSpec.default() | AnalysisSpec.report()`
: What to build. `.default()` is 6 factories plus 2 derived; `.report()` adds the terminal HTML
  dashboard that fans in over both levels. Specs compose with `|`, and the left-hand side's shared
  parameters win on a conflict. See {doc}`../injection` for the full preset table.

`states=("first", "last")`
: Which λ windows. Each one gets its own `ScopeStateSlice`, which resolves the concrete window at
  **run** time — the λ schedule is produced upstream during execution, so an injector cannot know
  the values when it wires the graph.

`inject_analysis` mutates `flow` **in place** and returns the description of what it added.

## Read the result

```python
print(f"Targets:         {len(result.targets)}")
print(f"Slices:          {len(result.slices)}")
print(f"Analysis nodes:  {len(result.analysis_nodes)}")
print(f"Total new nodes: {len(result.created_nodes)}")
print(f"Gated factories: {len(result.skipped)}")
```

```
Targets:         6
Slices:          12
Analysis nodes:  76
Total new nodes: 90
Gated factories: 16
```

`InjectionResult` carries, in full:

| Field | What it holds |
|---|---|
| `targets` | The `TargetNode`s the selector returned — node, kind, env, trial, stage, reverse, leg |
| `slices` | One `ScopeStateSlice` per `(target, window)` |
| `analysis_nodes` | Every analysis node, direct and derived and terminal |
| `collector` | The single `ScopeTrialCollector` funnel |
| `reporter` | The single `ScopeTrialReport` batch node |
| `s3_analysis_node` | The upload funnel, or `None` when no `s3_analysis_url` was given |
| `provenance` | `{node_id: trial key}` — how the collector knows which trial a node belongs to |
| `skipped` | `(target_id, factory_name, missing_capabilities)` for every gated factory |
| `created_nodes` | Everything above, as one list |

## Where the numbers come from

```
complex leg:  4 targets × 2 windows × (6 direct + 2 derived + 1 report)  = 72
binder leg:   2 targets × 2 windows × 1                                  =  4
                                                            analysis    = 76
                                                          + 12 slices
                                                          +  1 collector
                                                          +  1 reporter
                                                       created_nodes    = 90
```

The binder leg keeps **one** factory, not nine. That is environment gating.

## Environment gating

Every factory declares the physical capabilities it needs, and every environment declares what it
physically contains:

- `complex` → `{protein, ligand, water}`
- `binder` → `{ligand, water}`
- `target` → `{protein, water}`

The binder leg of an ABFE run is a ligand in water. It has no protein, so a ligand pose RMSD
(fitted on the protein), a protein RMSD, a binding-site RMSD, a protein-ligand contact fingerprint, an H-bond analysis and the report that
draws them are all impossible there. With the default `enforce_env=True` those factories are
**never created**, rather than created and left to fail at run time with `Protein selection matched
0 atoms`.

```python
for target_id, factory, missing in result.skipped:
    print(f"{factory:<20} gated off {target_id}: needs {sorted(missing)}")
```

Eight factory names appear across the 16 entries — `binding_site_rmsd`, `contact_barcode`,
`contact_frequency`, `contacts`, `hbonds`, `ligand_pose_rmsd`, `protein_rmsd`, `report` — two
binder targets × eight. Gating depends only on the environment, so `skipped` has one entry per
target, not per window. Only `ligand_rmsd` survives.

A target whose factories all gate out gets **no slice either**: an orphan slice would sit as a
graph leaf copying a trajectory for nodes that do not exist.

Pass `enforce_env=False` to disable gating. You almost never want to.

## Wiring rules worth knowing

```{admonition} One analysis chain per (target, window)
:class: important

Two `ScopeStateSlice` nodes feeding one analysis node would both emit
`ComplexProteinLigandTrajectoryNC`, and the scheduler's ancestor-collision guard refuses that. So
every `(target, window)` pair gets its own complete chain. This is also why a window list is the
main driver of node-count explosion — keep it short.

Every non-terminal analysis node therefore has exactly **one** predecessor. The terminal report is
the deliberate exception: fanning in over both wiring levels is what a terminal factory is *for*,
and it works because its predecessors all emit distinct artifact types.
```

```{admonition} Analysis is a diagnostic side branch: `fails_system=False`
:class: note

Every node `inject_analysis` creates — slices, analysis nodes, terminals, collector, reporter, and
the S3 uploader — carries `fails_system=False` by default. A failing contact analysis must not
abort the free-energy run it is observing.

The consequence is worth internalising: a broken analysis node **disappears quietly**. If a report
you expected is missing from `flow.leaf` and from S3, that is where to look first. Set
`fails_system=True` only in the rare case where analysis must block the whole system.
```

```{admonition} Derived nodes reach the report, not the collector
:class: note

`_contact_frequency` and `_contact_barcode` consume `ProLIFContactsCSVFile`, not the trajectory.
Their outputs are already reduced over frames and carry no frame axis, so they reach the terminal
report and `ScopeS3AnalysisBackup` but deliberately **not** `ScopeTrialCollector`. By design, not
a gap.
```

## Publishing the results

Give the injector an S3 prefix and it adds one upload funnel that every created node fans into, as
a side branch that is never linked to `leaf` — so an upload failure cannot gate the analysis
outputs:

```python
result = inject_analysis(
    flow,
    AnalysisSpec.default() | AnalysisSpec.report(),
    states=("first", "last"),
    s3_analysis_url="s3://my-bucket/analysis",
)
assert result.s3_analysis_node is not None
```

It uploads analysis artifacts only — never trajectories. See the **Admin Guide** for the bucket
layout and credentials.

## Next

- {doc}`inject-rbfe` — two ligands in one box
- {doc}`inject-cbfe` — three legs, two environments
- {doc}`rem-diagnostics` — is the λ ladder mixing at all?
- {doc}`../injection` — the full preset table, cost arithmetic, and every wiring rule
- amberstudio's [basic tutorial](https://rutgerslbsr.gitlab.io/amberstudio/user/tutorial_basic.html)
  for building and running the production flow itself

---

*Every snippet and every number on this page is pinned by
`tests/docs/test_tutorial_abfe.py`.*
