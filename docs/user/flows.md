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

A single-trajectory analysis flow (legacy, built for analysis *outside* amberstudio's production runs).

**Description:**
- Accepts trajectory + topology input artifacts on the flow root
- Runs analysis on them (RMSD, contacts, H-bonds, etc. per `AnalysisSpec`)
- Renders a per-system HTML report
- Renders per-trial statistics (collector + reporter)

The flow does **not** stage, extract, or upload data; analysis is read-only. It is designed to work on
trajectories already on disk in a pipeline. For re-running analysis on an S3Backup archive, use
`ScopeRerunFlow` instead.

**Parameters:**
- `spec` : `AnalysisSpec` (default `.default()`)
- `block_average` : bool (default `False`)
- `env` : str (optional; environment label for selector gating)

**Legacy runners (deprecated as of 2026-06-30):**

Three runner classes once implemented S3/tar staging, extracting archives and running the flow:

- `S3TarZekeAnalysisRunner` (archive format: single top-level `.tar`)
- `TarApoProteinRMSDRunner`
- `S3TarApoProteinRMSDRunner`

**These runners fail on S3Backup prefixes written after 2026-06-30.** They raise `LegacyBackupLayoutError`
naming the cutoff commit (`b3f1506`) and pointing to `scopererun` as the replacement. If you have
archives written *before* that date, the runners still work with `assume_legacy_layout=True`. For
all new rerun workflows, use **`ScopeRerunFlow`** and the `scopererun` CLI entry point instead.

The runners check for the `watpocket` module availability (via `find_spec`) and conditionally include
it in the analysis. S3 support is guarded behind a `try/except ImportError` for `S3Mover`/`S3URL`.

**See also:** Class `TrajectoryAnalysisFlow` and runner docstrings in `src/amberscope/flows/trajectoryanalysis.py`.

### ApoProteinRMSDFlow

A specialized flow for analyzing apoprotein (protein without ligand) trajectories using RMSD.

**Description:**
- Runs RMSD analysis on apoprotein structures
- Simpler than full `TrajectoryAnalysisFlow`
- Useful for studying protein motion in the absence of the ligand

**See also:** Class `ApoProteinRMSDFlow` in `src/amberscope/flows/trajectoryanalysis.py`.

## Backup re-analysis flows

### ScopeRerunFlow

Re-run trajectory and REM analysis on an S3Backup prefix, stage locally, and publish results in the same
S3 key shape a normal production run produces.

```python
from amberscope.flows import ScopeRerunFlow

flow = ScopeRerunFlow(
    name="rerun",
    s3_backup_url="s3://bucket/backup",
    staged_root="/path/to/stage",
    analysis_spec=AnalysisSpec.rmsd() | AnalysisSpec.rem(),
)
```

**Description:**
- Discovers an S3Backup directory tree (written by `s3_backup_url=` in a live run)
- Downloads trajectories and remlogs, stages them locally
- Builds one `Pipeline` per `(system × run_group)` with analysis nodes
- Publishes results as `ScopeS3AnalysisBackup` would (if `s3_analysis_url` is given)
- Runs with a real `Pipeline` + `ReferenceScheduler`, so ordering, checkpoints, and logging are standard

**Parameters:**

- `name` : str, default `"rerun"`
  - Flow name for generated work node ids

- `s3_backup_url` : str
  - S3 prefix (e.g., `s3://bucket/backup/jmc28-a1b2c3d4-2024-08-11/`). The run group name
    (sysname, hash, date) is extracted and pinned to ensure output keys match what a live run
    over the same source data would have produced.

- `staged_root` : str (or Path)
  - Local directory for staging. The flow creates `{staged_root}/{sys}-{hash}-{date}/` per system.

- `analysis_spec` : `AnalysisSpec`, optional
  - Which analyses to run (trajectory, REM, etc.). Defaults to `AnalysisSpec.default()`.

- `s3_analysis_url` : str, optional
  - S3 prefix where results are published (e.g., `s3://bucket/analysis`). A `rerun/` sub-prefix
    is appended by default to avoid colliding with live run outputs; pass `no_rerun_subprefix=True`
    to disable.

- `flow_name` : str, optional
  - Amberstudio flow name that created the backup (recovered from the backup script object by default).
    Use this if recovery fails and the node-id reconstruction is ambiguous.

**Attributes:**

- `s3_backup_url`, `staged_root`, `flow_name`, `run_group_key` (the extracted `sysname`, `hash`,
  `date`)
- `backup_index` -- discovered S3 object tree
- `analysis_nodes` -- one `ScopeRerunSource` per trial+leg

**Constraints and gotchas:**

- **Only endpoint-λ trajectories are available.** S3Backup writes only trajectory frames at MD
  endpoints (λ=0, λ=1), not intermediate windows. If you need all windows, re-run the MD itself.
- **`RunConfigFile` is absent, so `timask`/`scmask` are unrecoverable.** These are read from the
  original mdin (or Amber defaults) during MD; they are not written to S3Backup. If your custom
  analysis needs them, store them separately or include them in the backup manually.
- **Node-id reconstruction assumes one of two conventions.** If your flow is non-standard (not in
  the six production flows), pass `flow_name=` explicitly to help the stager.
- **Remlogs are decompressed.** `.tar.zst` archives in the backup are extracted before analysis,
  because REM nodes expect uncompressed `Remlog` artifacts (suffix `.log`).

**See also:**
- {doc}`rerun` in the **User Guide** for invocation, backup node-id conventions, output contract,
  and S3 metadata markers
- Class `ScopeRerunFlow` in `src/amberscope/flows/rerun.py`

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

```{note}
For a **CBFE** production flow use `with_cbfe_analysis()` instead. CBFE is mixed-topology: the
`complex` leg carries both ligands while `binder_src` and `binder_dst` each hold one, and
`with_analysis(flow, spec, ligands=...)` applies one flat list to every leg — building `resname L02`
analyses on a `binder_src` box, where they match zero atoms.

```python
from amberscope.flows import with_cbfe_analysis

flow = with_cbfe_analysis(FlowCBFEProduction(...), spec=AnalysisSpec.default())
```

It takes the same arguments, scopes the ligands per leg, and still produces exactly one collector
and one reporter across all three. See
[Three legs: mixed-topology CBFE](#three-legs-mixed-topology-cbfe).
```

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
