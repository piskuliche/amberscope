# Injection: attaching analysis to workflows

The `inject_analysis()` function solves the core problem: how to attach post-hoc trajectory analysis to **any** amberstudio flow, including alchemical (`LambdaMDRun`) output, without hand-wiring each analysis chain. This page explains the problem, the solution, and how to use it.

## The problem: alchemical trajectories are different

`LambdaMDRun` and every other `BaseLambdaMDWorkNode` emit *collection* artifacts:

- `BaseTrajectoryStatesFile` -- one trajectory file per lambda value
- `BaseMdoutStates` -- energy/data per lambda
- `BaseRestartStatesFile` -- restart frames per lambda

These live in a different artifact hierarchy from regular MD output:

- `MDRun` emits `BaseTrajectoryFile`, `BaseTopologyFile`, `BaseStructureReferenceFile`

**Every trajectory-analysis worknode declares:**

```python
input_artifact_types = (BaseTopologyFile, BaseTrajectoryFile)
```

So none of them can consume alchemical output directly. Before `amberscope`, if you wanted to analyze a `LambdaMDRun` trajectory, you had to hand-wire it yourself using `amberstudio.worknodes.analysis.filterstates.FilterStates` and carefully manage the wiring to avoid triggering the ancestor-collision guard.

## The solution: ScopeStateSlice

`ScopeStateSlice` is an adapter that bridges the gap. It takes a lambda-keyed collection and extracts one window:

```python
from amberscope.worknodes import ScopeStateSlice

# Resolve "first" (or "last", or a specific lambda value) at run time
slice_node = ScopeStateSlice(
    wnid="slice_t1_c_abfe",
    state="first",
)
```

### How it works

1. **Resolves the window at run time**, never at DAG-build time. The `LambdaSchedule` is produced upstream *during execution*, so a DAG injector cannot know the concrete lambda values when it wires the graph. `state` accepts:
   - `"first"` -- first lambda value emitted
   - `"last"` -- last lambda value emitted
   - A numeric lambda value (e.g., `0.5`) -- exact match

2. **Forwards topology and structure reference**. The downstream analysis node therefore has the slice as its *only* predecessor, which avoids the ancestor-collision guard in `amberstudio.schedulers.schedulers.BaseScheduler.get_output_from_ancestors`.

3. **Stamps provenance**. Reads `stage`, `trial`, `reverse` off the input `BaseMdoutStates` (preserved there by `BaseLambdaMDWorkNode.fill_output_artifacts()`) and adds the resolved lambda value to every emitted artifact. Trial identity is never re-derived from node ids.

4. **Symlinks the trajectory instead of copying it** (`link_trajectory="auto"`, the default, on local runs). A default `FlowABFEProduction` injection creates 12 slices; at GB-scale production `.nc` files, copying would duplicate tens of GB for nothing, since every analysis worknode reads the trajectory in place through `mda.Universe`. Topology and reference are still copied, and links are stored relative so the tree can be moved. See `worknodes` in the **Dev Guide** for the three modes and the two hazards symlinks introduce (checkpoint-restore coupling and write-through aliasing).

### Input and output artifacts

| Input | Type |
|-------|------|
| Topology | `BaseTopologyFile` |
| States | `BaseTrajectoryStatesFile` |
| Mdout | `BaseMdoutStates` (optional) |
| Restart states | `BaseRestartStatesFile` (optional) |
| Reference | `BaseStructureReferenceFile` (optional) |

| Output | Type | Provenance |
|--------|------|-----------|
| Trajectory | `BaseTrajectoryFile` | stage, trial, reverse, lambda_value |
| Topology | `BaseTopologyFile` | stage, trial, reverse, lambda_value |
| Reference | `BaseStructureReferenceFile` | stage, trial, reverse, lambda_value |

## The injector: inject_analysis()

```python
from amberscope.injection import inject_analysis, AnalysisSpec

result = inject_analysis(
    flow,
    spec=AnalysisSpec.rmsd(),
    select=production_trials,
    states=("first", "last"),
    collect=True,
    report=True,
    wnid_prefix="scope",
    skippable=True,
)
```

### Parameters

**target** : `BaseFlow` or `Pipeline`
- Graph to mutate **in place**. The function adds nodes and edges to the DAG and returns an `InjectionResult`.

**spec** : `AnalysisSpec`, default `AnalysisSpec.default()`
- Which analysis nodes to create per `(target, window)`. Built from factory functions; compose multiple specs with `|`.

**select** : Selector callable, default `production_trials`
- Function that takes the DAG and returns a list of `TargetNode` objects. Selectors filter by:
  - Node id (glob patterns on `include=` and `exclude=`)
  - Node type (`kind="md"` or `kind="lambda"`)
  - Trial identity (regex on `t{n}_{env}_{flow}`, or live `node.trial` / `node.stage` / `node.reverse`)
  - Environment (`env="complex"` or `env="binder"`)
  
  Built-in selectors: `select_md_nodes`, `select_lambda_nodes`, `production_trials`.

**states** : Sequence of str or float, default `("first", "last")`
- Lambda windows to slice. Only used for `kind == "lambda"` targets. Each entry is resolved at run time by `ScopeStateSlice`.

**collect** : bool, default `True`
- Append a `ScopeTrialCollector` funnel over every created analysis node, rolling outputs into trial-indexed CSVs.

**report** : bool, default `True`
- Append a `ScopeTrialReport` after the collector, rendering an interactive plotly HTML dashboard. Ignored when `collect=False`.

**wnid_prefix** : str, default `"scope"`
- Prefix for every created work node id (e.g., `"scope_ligand_rmsd_t0_c_flow"`).

**skippable** : bool, default `True`
- `skippable` flag forwarded to the collector and reporter. Analysis nodes keep their factory defaults.

**link_trajectory** : `"auto"` | `"always"` | `"never"`, default `"auto"`
- Forwarded to every created `ScopeStateSlice`. `"auto"` symlinks the sliced trajectory on local runs and copies it whenever the node has a `remote_server`; `"always"` always symlinks; `"never"` always copies. See `worknodes` in the **Dev Guide** for the hazards.

**results_h5** : `"trajectory"` | `"summary"` | `"off"`, default `"trajectory"`
- Embed the analysis outputs in the flow's results archive (`ResultsH5Archive`, built by flows with `results_h5=True`). See *Embedding results in the results archive* below. A flow without an archive gets nothing embedded, whatever this says.

### Return value: InjectionResult

```python
@dataclass
class InjectionResult:
    targets: list[TargetNode]
    slices: list[ScopeStateSlice]
    analysis_nodes: list[BaseWorkNode]
    collector: Optional[ScopeTrialCollector]
    reporter: Optional[ScopeTrialReport]
    s3_analysis_node: Optional[ScopeS3AnalysisBackup]
    payloads: list[ScopeResultsH5Payload]   # one per results archive fed; empty without one
    provenance: dict[str, dict[str, Any]]
    skipped: list[tuple[str, str, frozenset[str]]]
    
    @property
    def created_nodes(self) -> list[BaseWorkNode]:
        """Every node this injection added, in creation order."""
```

The **provenance** dict maps each created node id to:

```text
{
    "env": "complex" or "binder",
    "trial": <int>,
    "stage": <str>,
    "reverse": <bool>,
    "lambda": "first" or "last" or <float>,
    "source": <id of the source MD/lambda node>
}
```

This mapping is passed to `ScopeTrialCollector` so trial identity is never re-derived from node ids downstream.

## AnalysisSpec: declarative analysis factories

An `AnalysisSpec` bundles:
- **Factories** -- callables that build analysis worknodes
- **Shared parameters** -- selection strings and block-averaging knobs

```python
from amberscope.injection import AnalysisSpec

# Single preset
spec = AnalysisSpec.rmsd()

# Compose with |
spec = AnalysisSpec.rmsd() | AnalysisSpec.contacts() | AnalysisSpec.hbonds()

# Customize parameters
spec = AnalysisSpec.rmsd(
    ligand_selection="@CA",
    protein_rmsd_mask=":1-290",
    binding_site_selection=":1-50",
)
```

### Presets

| Preset | Factories | Count | Notes |
|--------|-----------|-------|-------|
| `.rmsd()` | Ligand RMSD, Ligand pose RMSD, Protein RMSD, Binding-site RMSD | 4 | Ligand pose RMSD from amberscope; the rest from amberstudio |
| `.rmsf()` | Binding-site RMSF | 1 | From amberstudio |
| `.hbonds()` | Protein-ligand hydrogen bonds | 1 | From amberstudio |
| `.contacts()` | Protein-ligand contacts (ProLIF), **+ derived** contact-frequency summary and contact barcode | 1 + 2 derived | From amberscope |
| `.bridges()` | Salt bridges, water bridges | 2 | From amberscope |
| `.dihedrals()` | Ligand rotatable-bond dihedrals | 1 | From amberscope |
| `.report()` | Analysis HTML report | 1 terminal | Fans in over both levels |
| `.default()` | Ligand / ligand pose / protein / binding-site RMSD, Contacts, HBonds, **+ the 2 derived contact factories** | 6 + 2 derived | Excludes `.report()`, RMSF, bridges and dihedrals |
| `.rem()` | Replica-exchange walker diffusion | 1 + 9 derived + 1 terminal | Attaches to the **target**, not a slice |

**`.default()` is exactly** `_ligand_rmsd`, `_ligand_pose_rmsd`, `_protein_rmsd`,
`_binding_site_rmsd`, `_contacts`, `_hbonds`, plus the derived `_contact_frequency` and
`_contact_barcode`. It does **not** include RMSF, bridges, dihedrals or the report — compose those
in explicitly.

**Two ligand RMSDs, two questions.** `_ligand_rmsd` (`LigandRMSD`) fits each frame on the ligand
itself, so it removes the ligand's translation and rotation and reports only a change of its
internal shape; a ligand that slides out of the pocket intact scores near zero. `_ligand_pose_rmsd`
(`ScopeLigandPoseRMSD`) fits each frame on `protein_rmsd_mask` and measures the ligand heavy atoms
without fitting them, so it reports how far the ligand has moved or turned in the pocket. It needs
both a protein and a ligand, so it is gated off the binder, vacuum and target legs.

**`.report()` is excluded from `.default()`** because `AnalysisHTMLReport` is only worth building
over a spec that produces the artifacts its cards draw. (It no longer *crashes* on a partial input
set — it declares `need_all_input_artifacts=False` and degrades missing cards to placeholders — but
a report over three artifacts is mostly placeholders.)

**Derived factories are a real, supported second wiring level.** A factory marked
`@derives_from(parent)` hangs off *one named `factories` entry's node* rather than off the
trajectory: `ContactFrequencySummary` and `ContactBarcodePlot` both consume
`ProLIFContactsCSVFile`, so `.contacts()` ships all three, and `.default()` inherits them. A
derived factory carries its parent's `@requires` set, so the two gate out of an incompatible
environment together.

```{note}
Derived nodes reach the terminal fan-in (the report) and `ScopeS3AnalysisBackup`, but deliberately
**not** `ScopeTrialCollector`. The contact-frequency tables are already reduced over frames and
carry no frame axis, so the collector has nothing to do with them. This is by design, not a gap.
```

### `.rem()`: replica-exchange diagnostics

Answers a question the trajectory analyses cannot: **is the H-REMD ladder actually mixing?** A run
can produce clean RMSD, contact and H-bond analysis while the lambda ladder has a diffusion
bottleneck that quietly invalidates the free energy.

```python
from amberscope import AnalysisSpec, inject_analysis
from amberscope.injection import exchange_trials

inject_analysis(flow, AnalysisSpec.default() | AnalysisSpec.rem(), select=exchange_trials)
```

Two things make it behave differently from every other preset:

**It attaches to the target node, not to a `ScopeStateSlice`.** Its input is `Remlog`, which the
slice does not forward. And a remlog is *per run*: one `LambdaMDRun` writes one remlog no matter how
many windows are sliced out of it, so `.rem()` builds `1 + 9 + 1` nodes **per target**, not per
`(target, window)`. Changing `states=` does not change the REM node count.

**Pair it with `exchange_trials`.** `LambdaMDRun` only writes a remlog when `exchange=True`, so
pointing `.rem()` at a non-exchange trial would create nodes whose only input never arrives.
`exchange_trials` is `production_trials` narrowed to the targets that actually exchange. (The
shipped `FlowABFEProduction` builds its production trials with exchange on, so in practice this
selects all of them.)

REM factories carry **no capability requirements**, so no environment gates them out — a ladder is
worth diagnosing on a binder leg exactly as much as on a complex leg.

Its shared parameters are `rem_exchange_interval` (default `1.0`, i.e. rates per exchange attempt)
and `rem_blocks` (default `2`, the convergence-check block count).

`.rem()` is deliberately **not** part of `.default()`: a default ABFE production run already injects
80 nodes, and this adds 11 per target on top.

### Shared parameters

Available across all specs (customize by composing):

```python
spec = AnalysisSpec.rmsd(
    ligand_selection="@CA",
    protein_rmsd_mask=":1-290",
    binding_site_selection=":1-50",
    # Block averaging (for RMSD, RMSF, HBonds)
    block_average=True,
    block_n_blocks=5,
    block_size=None,
    block_confidence_level=0.95,
)
```

When specs compose with `|`, the left-hand side's parameters win on conflict.

## Wiring rules and invariants

### MD targets vs. lambda targets

- **MD** (`kind="md"`): Analysis nodes attach directly to `MDRun`. No adapter needed.
- **Lambda** (`kind="lambda"`): One `ScopeStateSlice` is inserted per requested window, and analysis nodes hang off *the slice*.

### One analysis chain per (target, window)

This is a hard constraint. Two `ScopeStateSlice` nodes feeding one analysis node would both emit (e.g.) `ComplexProteinLigandTrajectoryNC` and trip the ancestor-collision guard:

```python
# This wiring is forbidden:
flow.dag.add_edge(slice_1, rmsd_node)
flow.dag.add_edge(slice_2, rmsd_node)  # Collision! Both emit BaseTrajectoryFile
```

The injector enforces this by creating one complete analysis chain per `(target, window)` pair. If you need to analyze multiple windows, each gets its own chain.

### Cost arithmetic

`FlowABFEProduction` with the shipped defaults has 4 complex + 2 binder production trials.

With `states=("first", "last")` (2 windows), `AnalysisSpec.default()` (6 factories + 2 derived) and
the default `enforce_env=True`, the complex leg keeps all 6 factories and both derived nodes, while
the ligand-only binder leg keeps only `_ligand_rmsd`:

```
4 × 2 × (1 slice + 6 analysis + 2 derived)  =  72
2 × 2 × (1 slice + 1 analysis)              =   8
                                             ----
                                               80  slices + analysis nodes
                                             +  1  collector
                                             +  1  reporter
                                             ----
                                               82  == len(result.created_nodes)
```

Keep `AnalysisSpec.default()` lean, and narrow `select=` / `states=` when the graph gets uncomfortable.

## Two ligands: dual-topology RBFE

`FlowRBFEOptProduction` is dual-topology — both transforming ligands live in one trajectory, at
the Amber masks `:1` and `:2`. Every ligand-scoped analysis therefore describes *one* of them and
needs to run twice:

```python
from amberscope import inject_dual_topology_analysis

result = inject_dual_topology_analysis(
    flow,
    states=("first", "last"),
)
```

The defaults select `"resname L01"` and `"resname L02"`, which are what `BaseEdgeBuilder` (in
amberstudio) writes to the topology. These defaults also drive the `scopererun --dual-topology` flag,
so a re-analysis of an archived edge produces the same node ids — and therefore the same S3 keys —
as the original live run.

```{warning}
These are **MDAnalysis selections, not Amber masks.** The flow's `:1` / `:2` get translated to
resnames, not positional resids. Passing `":1"` or positional resids like `"resid 1"` fails at run
time with `ValueError: Ligand selection matched 0 atoms`, not at injection time.

If you need non-default selections, pass them explicitly (the same selections must be used for
reruns to keep the key set matching):

```python
result = inject_dual_topology_analysis(
    flow,
    ligand1="resname LIG1",  # custom selection for the source ligand
    ligand2="resname LIG2",  # custom selection for the destination ligand
    labels=("custom1", "custom2"),  # optional: custom output labels
    states=("first", "last"),
)
```
```

What you get:

- `ligand-rmsd@lig1.dat` / `ligand-rmsd@lig2.dat` per (trial, window) — the label goes in the
  filename, between the artifact prefix and its suffix
- metrics `ligand-rmsd@lig1` / `ligand-rmsd@lig2` in **one** `scope-trial-summary_<sysname>.csv`,
  so the two ligands are directly comparable and their statistics do not pool
- one `AnalysisHTMLReport` per (trial, window, ligand)
- one `scope-trial-report.html`, with one "Ligand RMSD" card carrying one trace per (trial, ligand)

For finer control, pass `LigandTarget` objects to `inject_analysis` directly — one per ligand, with
an optional per-ligand `binding_site_selection`:

```python
from amberscope import LigandTarget, inject_analysis

inject_analysis(flow, spec, ligands=(
    LigandTarget(label="lig1", selection="resname L01"),
    LigandTarget(
        label="lig2",
        selection="resname L02",
        binding_site_selection="protein and around 8 (resname L02)",
    ),
))
```

### What is shared, and what is duplicated

Duplicated per ligand: everything marked `@per_ligand` — ligand RMSD, ligand pose RMSD, binding-site RMSD/RMSF,
H-bonds, contacts (and the contact-frequency and barcode nodes derived from them), salt and water
bridges, dihedrals — plus one `AnalysisHTMLReport` each.

Shared across ligands: the `ScopeStateSlice`, the ligand-free analyses (`ProteinRMSD`), the
`ScopeTrialCollector` and the `ScopeTrialReport`.

```{note}
Do **not** reach for two `inject_analysis()` calls with different `wnid_prefix` values. That
produces two collectors (so no single table comparing the ligands) and two reporters that both
write `scope-trial-report.html` and collide when copied to the flow leaf — plus a duplicated
trajectory slice and a duplicated protein RMSD. One injection with `ligands=` is both cheaper and
correct: 16 nodes per (target, window) against 18, without the collisions.
```

(three-legs-mixed-topology-cbfe)=
## Three legs: mixed-topology CBFE

`FlowCBFEProduction` is **mixed**, and this is the one case `inject_dual_topology_analysis` gets
wrong. Its `complex` leg is dual-topology and carries both ligands, but `binder_src` and
`binder_dst` each hold a *single* ligand in water. A flat ligand list applies to every selected
target, so it builds `resname L02` analyses on a `binder_src` box that only contains `L01` — they
match zero atoms, and they fail at run time, long after the injection that created them looked fine.

Use `inject_cbfe_analysis` (or `with_cbfe_analysis`) instead:

```python
from amberscope.injection.inject import inject_cbfe_analysis

result = inject_cbfe_analysis(flow, spec, states=("first", "last"))
```

Each leg is analysed with the ligands it physically holds:

| leg | environment | ligands | example nodes |
|---|---|---|---|
| `complex` | `complex` | `lig1`, `lig2` | `ligand-rmsd@lig1`, `@lig2`, `protein-rmsd`, contacts, H-bonds |
| `binder_src` | `binder` | `lig1` only | `ligand-rmsd@lig1` |
| `binder_dst` | `binder` | `lig2` only | `ligand-rmsd@lig2` |

Two axes are doing the work, and only one of them is new. The **environment** axis already gated
the protein-requiring factories off both binder legs — `env_for_leg` collapses `binder_src` and
`binder_dst` to plain `binder`, because for capability purposes a ligand in water is a ligand in
water. The **leg** axis is what `inject_cbfe_analysis` adds: two legs share an environment but hold
different ligands, so the leg is what says *which*.

You still pass one `AnalysisSpec`. `inject_analysis` resolves `spec.factories_for(env)` per target,
so the same spec specialises itself per leg with no help from you.

The ligand pair is **positional**: entry 0 is what `binder_src` holds, entry 1 what `binder_dst`
holds. The labels are never consulted, so `--ligand`-style custom names work unchanged.

```{note}
This is deliberately **one** injection, not one per leg. `scope_trial_collect`,
`scope_trial_report` and `scope_s3_analysis` are fixed ids per `wnid_prefix`: reusing the prefix
silently merges every call onto the *first* collector (work nodes hash by id, so networkx keeps the
object it already stores, and that collector's provenance covers one leg), while varying the prefix
gives you N reporters whose `scope-trial-report.html` collide at `leaf`. Per-target ligands keep the
graph to exactly one collector, one reporter and one uploader.
```

### Live and rerun keys differ for CBFE

`scopererun` solves the same problem the other way, by running one pipeline per ligand-coherent
partition — it can, because it stages each partition separately. A live flow cannot: a flow is one
graph with one leaf.

The consequence is visible in S3. A **live** CBFE run publishes one `scope_trial_collect` spanning
all three legs; a **rerun** of the same edge publishes three, one each under `rerun/`,
`rerun_binder_src/` and `rerun_binder_dst/`. Per-analysis node ids are unaffected — they embed the
production trial id, so they agree — but the collector and reporter do not. ABFE and RBFE are
unaffected: neither has a single-ligand leg, so neither is ever partitioned.

### Telling the binder legs apart in the output

Both binder legs carry `env="binder"` in the trial summary CSV, and the leg deliberately does not
appear as a column — the output contract stays `env,trial,stage,lambda,metric,frame,time_ps,value`.
They are distinguished by their **metric label**: `ligand-rmsd@lig1` is `binder_src`,
`ligand-rmsd@lig2` is `binder_dst`. Per-leg ligand scoping is exactly what makes that label
unambiguous, so it is sufficient — but it is worth knowing when reading a CSV by hand.

### Acyclicity

`inject_analysis()` asserts that the flow remains acyclic after injection. If this assertion fails, your selector or state configuration is invalid.

## Embedding results in the results archive

amberstudio production flows built with `results_h5=True` write one `.h5` results archive per edge.
By default `inject_analysis()` also puts the analysis outputs into that archive, under
`/attachments/amberscope/`, so the archive alone is enough to redraw every analysis figure (it is
what affinity-rxiv's Trajectory tab reads). No extra call is needed:

```python
flow = FlowABFEProduction("abfe", heating_restraint_mask=":1", results_h5=True)
result = inject_analysis(flow, AnalysisSpec.default())                       # tier "trajectory"
result = inject_analysis(flow, AnalysisSpec.default(), results_h5="summary") # smaller
```

For every archive that feeds a downstream node, one `ScopeResultsH5Payload` node is added, fed by
the analysis nodes whose trials sit upstream of that archive, and edged into it. In a pipeline of
several flows each flow's archive receives only its own trials. Like every injected node, the
payload has `fails_system=False`; it never fails for lack of inputs and simply embeds what the
surviving analysis nodes produced.

**Tiers.** Which outputs go in is decided from the output contract, not a hand-kept list:

| `results_h5=` | Embeds | Grows with |
|---|---|---|
| `"trajectory"` (default) | everything in `"summary"`, plus the per-frame RMSD series, H-bond and bridge event tables, torsion angles, the long trial summary, the ProLIF contact table, the replica-exchange tables, the torsion depictions and the ProLIF network HTML | frames x trials |
| `"summary"` | per-trial reductions: trial statistics, block summaries, RMSF, contact frequencies, the per-window replica-exchange reductions, the REM summary JSON, every manifest | legs x trials x states x metrics |
| `"off"` | nothing; no payload node is created | -- |

**Never embedded**, at any tier: the rendered HTML reports, PNGs (the contact barcode is redrawn
from the ProLIF table), PDBs, and the two exchange-scaled replica-exchange tables
(`scope-rem-diffusion`, `scope-rem-walker-trajectory`). Trajectories never reach the payload.

Files of one kind are consolidated into one member (CSVs gain two leading columns, `source_node`
and `source_file`), and a file byte-identical to one already stored is stored once. amberstudio
caps each namespace at 32 MiB after compression and, if that is ever exceeded, drops the largest
members and lists them in the group's `omitted` attribute. On a real one-trial ABFE (100 frames
per window) the default tier was about 490 KiB in the file and `"summary"` about 75 KiB. The full
rules are rule 11 of the analysis output contract (see the **Dev Guide**).

**Reading it back** needs no work directory:

```python
from amberscope.analysis import extract_results_h5, read_results_h5, results_h5_attrs

members = read_results_h5("resultsh5_abfe.h5")   # {member: DataFrame or parsed JSON}
attrs = results_h5_attrs("resultsh5_abfe.h5")    # tier, versions, omitted, ...
root = extract_results_h5("resultsh5_abfe.h5", "restored/")
# restored/<source_node>/<source_file>, so analysis.load / analysis.plot work as on a work dir
```

All three raise `KeyError` for an archive without the group (it predates embedding, or was built
with `results_h5="off"`). The file name above is illustrative; use the archive your flow wrote.

## The grafts version (amberstudio grafts line only)

On an amberstudio that has `amberstudio.grafts` with the `Duty.RESULTS_ARCHIVE` facet, the same
analysis can be attached as a **graft** instead of injected. `amberscope.grafts` is not imported by
`import amberscope`; importing it on an amberstudio without grafts raises `ImportError`, and
`inject_analysis()` keeps working there unchanged.

```python
from amberscope.grafts import GraftScopeAnalysis

flow = FlowABFEProduction("abfe", ..., results_h5=True)
graft = GraftScopeAnalysis()      # same keywords as inject_analysis(), except select=
flow.attach(graft)                # before pipeline.append_flow(flow)
graft.result                      # the InjectionResult
```

Use `GraftScopeCBFEAnalysis` for CBFE (the counterpart of `inject_cbfe_analysis()`). The graft
builds the same nodes as `inject_analysis()` on the same flow. What differs:

- **Targets come from facets**: the nodes the flow labels `duty=PRODUCTION`. A flow that labels none
  is refused: `flow.attach()` raises `AttachmentError` and the flow is left untouched.
- **Nothing is linked to `leaf`.** The terminals, collector and reporter still run, but as side
  branches; the only path from the analysis to `leaf` is payload -> archive -> leaf. Without
  `results_h5=True` on the flow, the outputs stay in the work directories (and S3, if asked).
- **Attach the graft on every launch.** A graft changes the flow's graph when the script builds
  it. A resumed pipeline rebuilds its flows from the script, so a script that stops calling
  `flow.attach(graft)` silently loses the analysis nodes on resume.
- **One graft per flow.** `graft.result` belongs to the flow it was attached to; attaching the same
  instance to a second flow raises `AttachmentError`. Build a new graft for each flow.
- **A production node the selector cannot parse is reported.** A node labelled `duty=PRODUCTION`
  that is not a `LambdaMDRun` trial the selector recognises gets no analysis and is named in a
  WARNING; if no labelled node is left, `attach` raises `AttachmentError`.

## Selectors

A `Selector` is any callable that takes a `nx.DiGraph` and returns a `list[TargetNode]`.

### Built-in selectors

**`production_trials`**
- Selects all `LambdaMDRun` nodes matching the `t{n}_{env}_{flow}` pattern (the standard production trial wnid schema).
- Distinguishes production runs from heat/equilibration stages by testing the live `node.trial`, `node.stage`, `node.reverse` attributes.
- Recognises the `complex`, `binder`, `binder_src`, `binder_dst`, `target` and `vacuum` legs. `vacuum` is the gas-phase leg of ASFE/RSFE (`vacuum_leg="md"` or `"both"`); it contains only the ligand, so protein and water analyses are gated off it. It has not yet been checked against real gas-phase trajectories.
- Never selects a `pmemd --reweight` replay (`LambdaMDRun(reweight=True)`): it writes no trajectory of its own.

**`select_md_nodes(include=None, exclude=None)`**
- Selects all `MDRun` nodes.
- `include` and `exclude` are glob patterns on `node.id`.

**`select_lambda_nodes(base=LambdaMDRun, include=None, exclude=None)`**
- Selects all `BaseLambdaMDWorkNode` subclasses (default `LambdaMDRun`).
- `include` and `exclude` are glob patterns on `node.id`.

### Example: custom selector

```python
from amberscope.injection.selectors import TargetNode

def select_binder_trials_only(dag):
    """Select only binder production trials."""
    nodes = []
    for node in dag.nodes:
        if hasattr(node, "trial") and node.trial is not None:
            if node.id.endswith("_binder_flow"):  # or check node attributes
                nodes.append(TargetNode(node, kind="lambda", env="binder", trial=node.trial))
    return nodes

result = inject_analysis(
    flow,
    AnalysisSpec.rmsd(),
    select=select_binder_trials_only,
)
```

## Example: end-to-end injection

```python
from amberstudio.flows import FlowABFEProduction
from amberstudio.schedulers import DefaultScheduler
from amberstudio.pipeline import Pipeline
from amberscope.injection import inject_analysis, AnalysisSpec, production_trials

# Create a pipeline and flow
pipeline = Pipeline(
    "abfe",
    cwd="./systems",
    scheduler=DefaultScheduler(max_cores=20),
)

flow = FlowABFEProduction(
    heating_restraint_mask=":1-290&!@H=",
    complex_restraint_mask=":1-290&!@H=",
)

pipeline.append_flow(flow)

# Inject analysis: RMSD at first and last lambda
result = inject_analysis(
    flow,
    AnalysisSpec.rmsd(),
    select=production_trials,
    states=("first", "last"),
)

print(f"Injected {len(result.created_nodes)} nodes")
print(f"Analysis nodes: {[n.id for n in result.analysis_nodes[:5]]}")
print(f"Collector: {result.collector.id if result.collector else None}")
print(f"Reporter: {result.reporter.id if result.reporter else None}")

# Run the pipeline
pipeline.launch()
```

## See also

- **Dev Guide** > `worknodes` -- reference for all injected worknodes
- **Dev Guide** > `artifacts` -- reference for artifact classes
- {doc}`flows` -- the preset `ScopeMDAnalysisFlow` and `with_analysis()` helper
