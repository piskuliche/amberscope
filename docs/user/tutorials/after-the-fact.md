# Analyse a run that has already finished

**Goal:** get analysis out of a run that is over. Two situations, two answers:

**(a)** The run wrote an `S3Backup`, and you want to re-run the pipeline over it —
`scopererun`, or `local_rerun_pipeline` if the run's files are already on local disk.

**(b)** There is no pipeline to re-run, and you just have output files in a directory —
`amberscope.analysis` reads them directly.

---

## (a) Re-analyse an archived backup

`S3Backup` is amberstudio's *write-only* funnel: production flows push per-trial trajectories,
restarts, mdouts and remlogs to an `s3://…` prefix, and nothing in amberstudio can point back at
that prefix afterwards. `scopererun` is the read side.

### The command

```bash
scopererun s3://my-bucket/backups/campaign \
    --out ./stage \
    --analysis default \
    --analysis rem \
    --states first,last \
    --s3-analysis-url s3://my-bucket/analysis \
    --dry-run
```

| Flag | Meaning |
|---|---|
| *(positional)* | The S3 backup prefix to read. A whole campaign, or one run group. |
| `--out` | Local staging directory. |
| `--analysis` | A spec preset. **Repeatable**; the presets compose with `\|`. |
| `--states` | λ windows, default `first,last`. |
| `--s3-analysis-url` | Where results are published. A `rerun/` sub-prefix is appended by default. |
| `--dry-run` | Index, plan and run both pre-flight guards, then stop — **before any bytes move**. |

Run it with `--dry-run` first, always. The guards, the CBFE leg partitioning and the aggregate
download budget all fire inside `plan()`, which `--dry-run` stops after; a whole-campaign sweep
that is going to be refused should be refused before it downloads 90 GB.

Drop `--dry-run` to execute. Other flags worth knowing: `--group` / `--exclude-group` / `--trial` /
`--leg` to narrow the sweep, `--max-total-bytes` for the aggregate download budget,
`--keep-going` / `--fail-fast`, `--keep-local` to retain each staged tree, and `--flow-name` as the
escape hatch when node-id convention recovery is ambiguous. `scopererun --help` is authoritative;
{doc}`../rerun` documents each one.

### Dual-topology edges

```bash
scopererun s3://my-bucket/backups/edge --out ./stage --dual-topology --dry-run
```

`--dual-topology` is shorthand for the standard RBFE pair, and it resolves through the *same*
`dual_topology_ligands()` that a live `inject_dual_topology_analysis` uses — which is what makes a
rerun's node ids, and therefore its S3 keys, match the live run's. For anything else, use
`--ligand LABEL=SELECTION`, repeatably:

```bash
scopererun s3://my-bucket/backups/edge --out ./stage \
    --ligand "lig1=resname L01" --ligand "lig2=resname L02"
```

Two guards fire on `--dry-run`, before any download:

- **Two or more ligands aimed at a single-ligand CBFE leg** (`binder_src` / `binder_dst`). By
  default (`--auto-legs`, on) this triggers automatic partitioning into ligand-coherent runs: the
  complex and dual-topology legs keep both ligands, `binder_src` keeps ligand 1 and `binder_dst`
  keeps ligand 2, each partition publishing under its own sub-prefix suffix. `--no-auto-legs`
  restores a hard refusal.
- **An edge re-analysed with no ligand selections at all**, when a per-ligand factory would
  actually be created. Escape with `--allow-pooled-ligands` to analyse it as one pooled, unlabeled
  series — which is usually not what you want.

### From Python

`S3BackupAnalysisRunner` is the API under the CLI. Its four stages are separately callable:

```python
from amberscope.rerun.runner import S3BackupAnalysisRunner
from amberscope.injection import AnalysisSpec

runner = S3BackupAnalysisRunner(
    "s3://my-bucket/backups/campaign",
    output_root="./stage",
    spec=AnalysisSpec.default() | AnalysisSpec.rem(),
    s3_analysis_url="s3://my-bucket/analysis",
)
index = runner.index()
units = runner.plan()      # guards, partitioning and the byte cap all fire here
results = runner.run()     # index -> plan -> fetch -> analyze
```

Each unit's staged tree is reaped as soon as its analysis is **verified** at the destination, so
peak local usage is one unit rather than the whole sweep. Pass `keep_local=True` to keep them.

### If the run's files are on local disk

`local_rerun_pipeline` takes one folder per trial and returns a pipeline ready to launch. Each
folder holds that trial's topology (`.parm7`), the trajectories of the windows you want
(`<leg>_<system>_<lambda>.nc`) and, for the replica-exchange diagnostics, its exchange log
(`remd_<system>.log`) — the files a production trial's own node folder already contains.

```python
from amberscope.injection import AnalysisSpec
from amberscope.rerun.local import LocalTrial, local_rerun_pipeline

pipeline = local_rerun_pipeline(
    "ejm31",
    [LocalTrial(f"abfe/ejm31/t{n}_{leg}_abfe", n, leg) for n in (1, 2, 3) for leg in ("complex", "binder")],
    out="rerun",
    spec=AnalysisSpec.default() | AnalysisSpec.rem(),
    max_cores=8,
)
pipeline.launch()
```

Outputs land in `rerun/ejm31/`, one folder per analysis node, named as a live run names them. The
trial folders are read, never written. Three trials per leg of a 36-window ABFE, first and last
windows of 100 frames each, take about five minutes on 8 cores.

A spec with the replica-exchange diagnostics needs an exchange log in every trial folder, and is
refused otherwise.

If a trial folder also holds the run's reference structure (`<leg>ref_<system>_<lambda>.rst7`, the
file the engine was given as `-ref`), the RMSD analyses measure from it, as they do in a live run.
Without it they measure from the first analysed frame, and the numbers differ.

### If you need to wire the flow yourself

`ScopeRerunFlow` is the narrow, no-S3 layer: hand it `ScopeRerunSource` nodes and it wires the
analysis subgraph below them through the *live* injector, so a rerun cannot drift from a live run.

```python
from amberscope.flows import ScopeRerunFlow
from amberscope.injection import AnalysisSpec
from amberscope.worknodes import ScopeRerunSource

sources = [
    ScopeRerunSource(
        f"t{trial}_complex_abfeproduction",
        trial_dir=f"./stage/mysys-a1b2c3d4-2026-08-11/__trials__/t{trial}_complex",
        trial=trial,
        leg="complex",
        env="complex",
    )
    for trial in (0, 1)
]

flow = ScopeRerunFlow(
    sources=sources,
    spec=AnalysisSpec.ligand_rmsd(),
    states=("first", "last"),
)
```

Two sources × two windows gives four `ScopeStateSlice` nodes and four analysis nodes, plus the
usual single collector and reporter. An empty `sources` list is refused up front — this flow
analyses what you staged, so nothing staged is an error rather than an empty run. So are two
ligands aimed at a single-ligand CBFE leg: a flow *is* one graph and has nothing to split, which is
why partitioning lives in the runner (one `ScopeRerunFlow` per partition, each of which passes).

See {doc}`../flows` for the full signature.

```{admonition} Limits of re-analysing a backup
:class: warning

**Only endpoint-λ trajectories are in the backup.** `S3Backup` writes trajectory frames at the MD
endpoints (λ=0, λ=1), not the intermediate windows. If you need an interior window, you must re-run
the MD — no amount of re-analysis recovers frames that were never uploaded.

**`RunConfigFile` is absent, so `timask`/`scmask` are unrecoverable.** They were read from the
original mdin during MD and never written to the backup. Every ligand selection, mask and
binding-site definition has to be **re-supplied by hand**, via `--ligand` / `--dual-topology` or
the spec's selection parameters. Get one wrong and the node builds fine and matches zero atoms at
run time.

**Node-id reconstruction assumes one of two backup conventions.** If your flow is non-standard,
pass `--flow-name` explicitly. See {doc}`../rerun` for both conventions.
```

---

## (b) No pipeline at all: just read the files

If all you have is a directory of analysis outputs, you need neither a pipeline nor a scheduler nor
amberstudio's artifact machinery. `amberscope.analysis` reads them directly.

### What is in this directory?

```python
from amberscope.analysis import discover

for ref in discover("run/sysA/scope_contacts_t0_complex_abfe_last"):
    print(ref.prefix, ref.artifact_type.__name__, ref.dialect, ref.row_scope)
```

`discover` returns one `OutputRef` per recognised file, each carrying the artifact class, its
schema, its dialect and its row scope — so your code never has to know which producer wrote which
file.

### A timeseries, in one fixed shape

```python
from amberscope.analysis import read_series

series = read_series("run/sysA/rmsd_node/ligand-rmsd_sysA.dat")
list(series.columns)     # ['frame', 'time_ps', 'metric', 'value']
```

`read_series` is the **only** way to obtain a timeseries, and it always returns those four columns
with those dtypes, whatever the source — a whitespace `.dat`, a frame-dense CSV, or a sparse event
table. Downstream code stops branching on the producer.

```{note}
**Counts densify; magnitudes do not.** An event table only has rows for frames where something
happened, so `read_series` zero-fills a `count` against the frame axis: a frame with no H-bond
contributes `0`, which is what keeps an average honest.

A magnitude is different. There is no H-bond *distance* on a frame with no H-bond — it is
undefined, not zero — so magnitudes are never collected as series. Use `read_detail` to get them
over the events that exist, where the gaps stay `NaN`.
```

### The raw table, and everything at once

```python
from amberscope.analysis import read_directory, read_table
from amberscope.artifacts.analysis import WatpocketCSVFile

table = read_table("run/sysA/watpocket_node/watpocket_sysA.csv", WatpocketCSVFile)
tables = read_directory("run/sysA/watpocket_node")   # {name: DataFrame}
```

### Plotting

```python
from amberscope.analysis import for_artifact, figure_html

figure = for_artifact("run/sysA/rmsd_node/ligand-rmsd_sysA.dat")
figure.update_layout(title="my own title")
```

`plot.*` returns `plotly` figures, **never HTML** — so if you want your own styling, stop at the
figure. `figure_html` is the only thing that serializes one.

For the full reference — every primitive, the dialect table, and the densification rules — see
**Dev Guide** > `load_and_plot`.

## Next

- {doc}`../rerun` — every `scopererun` flag, the backup node-id conventions, the output contract
  and the S3 metadata markers
- {doc}`rem-diagnostics` — `--analysis rem` is the most common reason to re-analyse a backup
- **Admin Guide** — bucket layout, credentials, and the analysis upload prefix
- **Dev Guide** > `load_and_plot` — the complete reading and plotting API

---

*Every command line, snippet and claim on this page is pinned by
`tests/docs/test_tutorial_rerun.py`. The CLI snippets are guarded by parsing the exact argv — never
by executing it against S3.*
