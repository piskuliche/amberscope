# Flows reference

This page documents the preset flows available in `amberscope`. All flows are importable from `amberscope.flows` and are visible to the amberstudio CLI.

## Single-trajectory analysis flows

### ScopeMDAnalysisFlow

```python
from amberscope.flows import ScopeMDAnalysisFlow
from amberscope.injection import AnalysisSpec

flow = ScopeMDAnalysisFlow(
    name="my_analysis",
    spec=AnalysisSpec.rmsd(),
)
```

A simple reusable flow that wires a single trajectory to an analysis pipeline.

**Description:**
- Accepts topology + trajectory input artifacts on the flow root
- Fans out to one analysis node per `AnalysisSpec` factory (e.g., ligand RMSD, protein RMSD, binding-site RMSD)
- Terminal factories (e.g., report nodes) fan in before the flow leaf

**Parameters:**

- `name` : str, default `"scope_mdanalysis"`
  - Flow name; every created work node id ends with `_{name}`

- `spec` : `AnalysisSpec`, optional
  - Which analysis nodes to create. Defaults to `AnalysisSpec.default()`.

- `env` : str, optional
  - Environment label (e.g., `"complex"`, `"binder"`) recorded on the synthetic `TargetNode` handed to factories. Used by factories to specialize per trial.

- `trial` : int, optional
  - Trial index recorded on the synthetic `TargetNode`.

**Attributes:**

- `spec` : `AnalysisSpec` -- the spec used to build the flow
- `analysis_nodes` : list of worknodes hanging directly off root
- `terminal_nodes` : list of fan-in nodes between analysis nodes and leaf

**Example:**

```python
flow = ScopeMDAnalysisFlow(
    "demo",
    spec=AnalysisSpec.rmsd() | AnalysisSpec.contacts(),
    env="complex",
    trial=0,
)

print(f"Analysis nodes: {[n.id for n in flow.analysis_nodes]}")
# Output: ['ligand_rmsd_demo', 'protein_rmsd_demo', 'binding_site_rmsd_demo', 'prolif_contacts_demo']
```

## Trajectory analysis flows: migrated from ideayacustom

The following flows were moved from `ideayacustom` to reduce coordinated releases. They are re-exported from `amberscope.flows`.

### TrajectoryAnalysisFlow

A comprehensive trajectory analysis flow with S3/tar staging and runner support.

**Description:**
- Stages trajectories from S3 (optional, via `S3Mover`)
- Extracts tar/zstd archives (optional)
- Runs analysis on local trajectories
- Uploads results back to S3 (optional)

**Parameters:**
- Block-averaging configuration (inherited from `AnalysisSpec`)
- S3 bucket and path configuration (for runner variants)
- Ligand selection, protein mask, binding site selection

**Runners:**

The flow is used by three runner classes that handle S3/tar staging:

- `S3TarZekeAnalysisRunner` -- downloads from S3, extracts, analyzes locally, uploads results
- `TarApoProteinRMSDRunner` -- extracts apo-protein trajectories, runs RMSD
- `S3TarApoProteinRMSDRunner` -- S3 variant of apo-protein runner

These runners check for the `watpocket` module availability (via `find_spec`) and conditionally include it in the analysis. S3 support is guarded behind a `try/except ImportError` for `S3Mover`/`S3URL`.

**See also:** Class `TrajectoryAnalysisFlow` and runner docstrings in `src/amberscope/flows/trajectoryanalysis.py`.

### ApoProteinRMSDFlow

A specialized flow for analyzing apoprotein (protein without ligand) trajectories using RMSD.

**Description:**
- Runs RMSD analysis on apoprotein structures
- Simpler than full `TrajectoryAnalysisFlow`
- Useful for studying protein motion in the absence of the ligand

**See also:** Class `ApoProteinRMSDFlow` in `src/amberscope/flows/trajectoryanalysis.py`.

## Helper function: with_analysis()

```python
from amberscope.flows import with_analysis
from amberstudio.flows import FlowABFEProduction
from amberscope.injection import AnalysisSpec

flow = FlowABFEProduction(...)
flow = with_analysis(
    flow,
    spec=AnalysisSpec.rmsd(),
    select=production_trials,
    states=("first", "last"),
)
```

A thin fluent wrapper around `inject_analysis()` for convenient chaining.

**Parameters:**

- `flow` : `BaseFlow`
  - Flow to mutate and return

- `spec` : `AnalysisSpec`, optional
  - Defaults to `AnalysisSpec.default()`

- `**kwargs`
  - Passed through to `inject_analysis()`: `select`, `states`, `collect`, `report`, `wnid_prefix`, `skippable`

**Returns:** The same `flow` instance, now carrying the analysis subgraphs

**Example:**

```python
from amberscope.flows import with_analysis
from amberscope.injection import AnalysisSpec, production_trials

flow = (
    FlowABFEProduction(...)
    |> with_analysis(
        spec=AnalysisSpec.rmsd() | AnalysisSpec.contacts(),
        select=production_trials,
        states=("first",),
    )
)
```

Note: Python does not yet support the `|>` pipe operator, so actual code uses method chaining or sequential assignment.

## Listing flows via CLI

All amberscope flows are discoverable via `amberstudio`'s CLI. Ensure `amberscope` is imported:

```bash
# List all flows
python -c "import amberscope; from amberstudio.cli import printflow; printflow('--module', 'amberscope.flows')"

# Or use amberstudio's CLI directly if available
printflow --module amberscope.flows

# Print a single flow
printflow --module amberscope.flows ScopeMDAnalysisFlow
```

Output shows the DAG structure, input/output contracts, and node details.

## Design patterns

### Composing specs

Specs compose with `|` to build larger analysis pipelines:

```python
spec = (
    AnalysisSpec.rmsd()
    | AnalysisSpec.contacts()
    | AnalysisSpec.hbonds()
    | AnalysisSpec.bridges()
    | AnalysisSpec.report()
)
```

Left-hand parameters win on conflict, so you can override defaults:

```python
spec = (
    AnalysisSpec.rmsd(protein_rmsd_mask=":1-100")
    | AnalysisSpec.contacts(ligand_selection="@CA")
)
```

### Using with custom flows

You can inject analysis into any `BaseFlow`:

```python
from amberscope.flows import with_analysis
from amberstudio.flows import FlowRoeRelax  # or any custom flow
from amberscope.injection import AnalysisSpec

flow = FlowRoeRelax(...)
flow = with_analysis(
    flow,
    spec=AnalysisSpec.default(),
    select=select_all_nodes,  # Your custom selector
    states=("first", "last"),
)
```

### Staged analysis

Inject different analysis at different points in a pipeline:

```python
pipeline = Pipeline("demo", cwd="./systems", scheduler=...)
pipeline.append_flow(FlowABFEProduction(...))

# Inject staging-specific analysis if needed
pipeline.append_flow(ScopeMDAnalysisFlow(
    "post_abfe",
    spec=AnalysisSpec.rmsd(),
))
```

## See also

- {doc}`injection` -- detailed explanation of `inject_analysis()` and selectors
- **Dev Guide** > `worknodes` -- all available worknodes
- **Dev Guide** > `artifacts` -- artifact reference
