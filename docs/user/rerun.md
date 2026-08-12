# Re-running analysis on an S3 backup

The `scopererun` command re-runs trajectory analysis and replica-exchange diagnostics on an
S3Backup prefix (written by a prior `amberstudio` run with `s3_backup_url=`), and publishes the
results in the same S3 key structure a live run would have produced.

## Invocation

```bash
# Minimal: stage locally and analyze
scopererun s3://bucket/backup/jmc28-a1b2c3d4-2024-08-11 \
  --out ./stage

# Full: analyze, upload, and control the destination
scopererun s3://bucket/backup/jmc28-a1b2c3d4-2024-08-11 \
  --out ./stage \
  --s3-analysis-url s3://bucket/analysis \
  --analysis rem \
  --allow-overwrite
```

### Arguments and options

- `s3_backup_url` (positional)
  - S3 prefix of the backup tree to re-analyze.

- `--out PATH` (required)
  - Local directory for staging. The command creates `{out}/{sysname}-{hash}-{date}/` per system.

- `--analysis SPEC` (default `default`, repeatable)
  - Analysis preset. Repeat the flag to compose several (the presets are OR-ed with `|`).
    Choose from `binding-site-rmsd`, `bridges`, `contacts`, `default`, `dihedrals`, `hbonds`,
    `ligand-rmsd`, `protein-rmsd`, `rem`, `report`, `rmsd`, `rmsf`. The common ones:
    - `rmsd` -- ligand/protein/binding-site RMSD (no report, no REM)
    - `contacts` -- protein-ligand contacts
    - `rem` -- replica-exchange diagnostics (REM family only, no trial aggregation)
    - `report` -- per-trial aggregation and HTML dashboard
    - `default` -- RMSD + contacts + report

- `--states STATES` (default `first,last`)
  - Comma-separated lambda windows to analyse. A backup only carries the **endpoint** windows, so
    this may name `first`/`last` or an endpoint lambda, never an intermediate one.

- `--group GROUP` / `--trial N` / `--leg LEG`
  - Narrow the rerun. `--group` restricts to one `<sysname>-<hash>-<date>` run group; `--trial` and
    `--leg` are repeatable (legs are `complex`, `binder`, `binder_src`, `binder_dst`).

- `--flow-name NAME`
  - Amberstudio flow name (e.g. `abfeproduction`, `cbfeproduction`). Normally recovered
    automatically from the backup's script object. Use this if recovery fails or your flow is
    non-standard.

- `--target {protein,nucleic}` (default `protein`)
  - Complex artifact family. A backup carries no `RunConfigFile`, so this cannot be recovered.

#### What to fetch

- `--no-trajectories`
  - Skip every endpoint `.nc` -- the cheap path for a replica-exchange-only rerun.

- `--with-restarts`
  - Also fetch the dedicated per-lambda `.rst7` nodes (they collide with the bulk node's).

#### Publishing

- `--s3-analysis-url S3_URL` (optional)
  - S3 prefix where results are published. **Omit it to analyse without publishing** -- there is no
    default derived from the backup URL.

- `--rerun-subprefix NAME` (default `rerun`)
  - Sub-prefix appended to `--s3-analysis-url`, so a rerun cannot silently merge into a live run's
    output. Give two reruns of the same group distinct values to keep them from colliding.

- `--no-rerun-subprefix`
  - Publish straight into `--s3-analysis-url`. This **will** collide with a live run's keys.

- `--allow-overwrite`
  - Skip the pre-flight check that refuses a destination which already holds objects.

#### Dual-topology edges

- `--ligand LABEL=SELECTION` (repeatable), `--dual-topology`, `--allow-pooled-ligands`
  - See [Dual-topology edges (RBFE and CBFE)](#dual-topology-edges-rbfe-and-cbfe) below.

#### Strictness

- `--no-strict-layout`
  - Warn instead of raising on a node directory matching neither naming convention.

- `--no-strict-trials`
  - Skip instead of raising on a staged trial missing a topology or trajectory.

#### Execution

- `--max-cores N` (default `1`)
  - Scheduler cores.

- `--link-trajectory {auto,always,never}` (default `auto`)
  - How `ScopeStateSlice` materializes the sliced trajectory.

- `--no-collect` / `--no-report`
  - Skip the trial collector / the trial report.

- `--dry-run`
  - Index and plan only: download nothing, launch nothing. The dual-topology guards below still
    run, so this is the cheap way to check an invocation.

- `-v` / `-vv`
  - INFO / DEBUG logging.

(dual-topology-edges-rbfe-and-cbfe)=
## Dual-topology edges (RBFE and CBFE)

An RBFE edge carries two transforming ligands in one trajectory. There is **no default** for this —
a backup carries no `RunConfigFile`, so `timask`/`scmask` are unrecoverable and the ligands have to
be named on the command line. `--dual-topology` shorthand-expands to the same ligand selections a
live `inject_dual_topology_analysis` would use, so a rerun's node ids (and therefore its S3 keys)
match the original run's.

### RBFE example

```bash
# Minimal: shorthand flag expands to resname L01 / resname L02
scopererun s3://bucket/rbfe-backup \
  --out ./stage \
  --dual-topology

# Explicit: same as above but spelled out
scopererun s3://bucket/rbfe-backup \
  --out ./stage \
  --ligand "lig1=resname L01" \
  --ligand "lig2=resname L02"

# Dry run: the guards fire before any download
scopererun s3://bucket/rbfe-backup \
  --out ./stage \
  --dual-topology \
  --dry-run
```

### Selections are resnames, not Amber masks or resids

A backup carries no `RunConfigFile`, so the original `timask` / `scmask` (which stored Amber masks
like `:1` and `:2`) are unrecoverable. Instead, you specify MDAnalysis selections — and the shipped
default uses the resnames that `BaseEdgeBuilder` (amberstudio) writes: `L01` and `L02` for RBFE.

```bash
# ✅ CORRECT: resname from amberstudio's BaseEdgeBuilder
scopererun s3://bucket/rbfe-backup --out ./stage --dual-topology

# ❌ WRONG: Amber masks don't work in MDAnalysis selections
scopererun s3://bucket/rbfe-backup --out ./stage \
  --ligand "lig1=:1" --ligand "lig2=:2"
# Error at run time: "Ligand selection matched 0 atoms"

# ❌ WRONG: positional resids, even if they happen to work, are fragile
scopererun s3://bucket/rbfe-backup --out ./stage \
  --ligand "lig1=resid 1" --ligand "lig2=resid 2"
```

### CBFE limitation and workarounds

CBFE is **mixed**: the complex leg carries both ligands, but `binder_src` and `binder_dst` each hold
only one. The `scopererun` command enforces a rule: you cannot give it two ligands when one of those
single-ligand legs is selected. This prevents the second selection from silently matching a water
molecule and publishing a plausible-looking (but wrong) series.

```bash
# ✅ CORRECT: analyze only the dual-topology leg
scopererun s3://bucket/cbfe-backup --out ./stage \
  --leg complex \
  --dual-topology

# WRONG: two ligands on a single-ligand leg
scopererun s3://bucket/cbfe-backup --out ./stage \
  --leg binder_src \
  --dual-topology
# Error (early): "2 ligands were requested, but the selection includes single-ligand leg(s): binder_src"
```

If you need to analyze the single-ligand legs, run them separately with one ligand and a distinct
`--rerun-subprefix` each time (because the collector and reporter node ids are fixed strings
`scope_trial_collect` / `scope_trial_report` with no leg component; two runs over one group would
otherwise collide in S3):

```bash
# Run 1: analyze the complex leg with both ligands
scopererun s3://bucket/cbfe-backup --out ./stage1 \
  --s3-analysis-url s3://bucket/analysis \
  --leg complex \
  --dual-topology

# Run 2: analyze binder_src with just lig1, using a distinct subprefix
scopererun s3://bucket/cbfe-backup --out ./stage2 \
  --s3-analysis-url s3://bucket/analysis \
  --rerun-subprefix "rerun_binder_src" \
  --leg binder_src \
  --ligand "lig1=resname L01"

# Run 3: analyze binder_dst with just lig2, using another distinct subprefix
scopererun s3://bucket/cbfe-backup --out ./stage3 \
  --s3-analysis-url s3://bucket/analysis \
  --rerun-subprefix "rerun_binder_dst" \
  --leg binder_dst \
  --ligand "lig2=resname L02"
```

### Guards and escape hatches

Two preflight guards prevent wrong combinations:

**Guard A: "2+ ligands on a single-ligand leg"** — Raises immediately if you pass two or more ligands
and any selected leg is `binder_src` or `binder_dst`. There is no opt-out for this guard, because
there is no correct reading of two ligands there.

**Guard B: "Edge without ligands"** — Raises if the system name is an edge (contains `~`) and you have
not specified any ligands, while a per-ligand analysis factory would actually be built. The check
respects environment gating: `--leg binder --analysis contacts` does **not** fire, because `_contacts`
requires protein+ligand and the ligand-only binder environment drops it. You can opt out with
`--allow-pooled-ligands` to analyse the edge with one pooled, unlabeled series (every per-ligand
metric stays in the output, labeled with the shared `ligand_selection` default of `"resname LIG"`).

```bash
# Raises on --dry-run before any download (guard B)
scopererun s3://bucket/rbfe-backup --out ./stage --dry-run
# Error: "ejm31~jmc27 is a dual-topology edge ... and 5 ligand-scoped analysis/analyses would run
# without a ligand selection"

# Opt out: analyse the edge with one pooled series (all metrics pooled, unlabeled)
scopererun s3://bucket/rbfe-backup --out ./stage \
  --allow-pooled-ligands

# Opt in: provide the ligands
scopererun s3://bucket/rbfe-backup --out ./stage \
  --dual-topology
```

## Backup node-id conventions

The stager reconstructs amberstudio flow node ids from the S3 backup tree. Two conventions exist,
depending on the flow that created the backup:

### Convention A (flow name in node id)

Used by `abfernaion` and `cbfeproduction`:

```
endpoint_complex_filter_t{trial}_{flow_name}
endpoint_binder_src_filter_t{trial}_{flow_name}
endpoint_binder_dst_filter_t{trial}_{flow_name}
filterout_complex_trajs_backup_t{trial}_{flow_name}
...
```

Flow name is **recovered from the node id itself** (e.g., `cbfeproduction`).

### Convention B (flow name not in node id)

Used by `abfeproduction`, `rbfeproduction`, `abfeoptproduction`, `rbfeoptproduction`:

```
t{trial}_complex[_equil2_rst7|_shifted_rst7|_trajs]
t{trial}_binder[_equil2_rst7|_shifted_rst7|_trajs]
...
```

Flow name is **recovered from the bare script object** (`<stem>-s3backup_{flowname}-<sys>-<H>-<D>.py`).
If recovery fails, pass `--flow-name {flowname}` explicitly.

## What is and is not in a backup

### Included

- **Endpoint-λ trajectories** (.nc or .dcd) -- MD frames at the first and last lambda windows only
- **Remlogs** (.log, archived as `.tar.zst`) -- exchange records for replica-exchange diagnostics
- **Topology** (.parm7)
- **Per-lambda restart files** (.rst7) -- one per window
- **Reference structure** (if provided)
- **Metadata**: mdin, lambda schedule, group files, NMR restraints
- **Captured script** -- the invocation that created the backup

### **NOT included**

- Intermediate-window trajectories (no dihedral or B-factor analysis)
- **`RunConfigFile`** -- time-domain masks (`timask`, `scmask`) are **unrecoverable**
  - If your analysis depends on these, you must manually include them or re-run the MD
- Checkpoint/restart libraries
- Build/compile logs

## Output contract

### Key structure

Results are published under `{s3_analysis_url}/[rerun/]{sysname}-{hash}-{date}/`:

```
s3://bucket/analysis/rerun/jmc28-a1b2c3d4-2024-08-11/
  scope_trial_collect-jmc28-a1b2c3d4-2024-08-11/
    (trial summary CSV)
  scope_trial_report-jmc28-a1b2c3d4-2024-08-11/
    (HTML dashboard)
  scope_ligand_rmsd_t0_complex-jmc28-a1b2c3d4-2024-08-11/
    (per-analysis node results)
  ...
  scopererun.py
    (the captured re-invocation script, for traceability)
```

The group name (`jmc28-a1b2c3d4-2024-08-11`) is pinned from the backup prefix. This ensures:
- Results are keyed by the **original hash** (source data), not today's date
- A reader can join analysis output to its source backup
- Reruns are distinguishable (by `S3` object metadata, see below) while maintaining key equivalence

### Pre-flight overwrite check

Before analysis runs, the command lists the destination prefix. If any objects already exist, it
aborts with an error listing the conflicting keys. Pass `--allow-overwrite` to proceed anyway (the
keys will be updated in place).

### S3 object metadata

Every uploaded object carries metadata markers:

- `amberscope-rerun=1` -- marks this as a rerun (vs a live run)
- `amberscope-source-backup` -- the source S3Backup URL
- `amberscope-run-date` -- ISO 8601 timestamp of the rerun
- `amberscope-flow-name` -- the reconstructed or supplied flow name (for diagnostics)

These are invisible to the key grammar but queryable via S3 HEAD requests or batch operations,
so a downstream reader can distinguish reruns from live analyses without changing the key names.

## Regex vs glob gotcha on include/exclude

The underlying `S3Mover` (from amberstudio) treats `include=` and `exclude=` as **regexes, not globs**.

```python
# ❌ WRONG: trying to exclude .nc files
s3_mover = S3Mover(config, exclude="*.nc")  # no files match this pattern!
                                             # (literal `*.nc` is not a regex)

# ✅ CORRECT: regex to exclude .nc files
s3_mover = S3Mover(config, exclude=r"\.nc$")
```

Additionally, `include` **short-circuits** `exclude`: if a key matches `include`, it is uploaded
regardless of `exclude`. The logic is fail-open (found remote objects before filtering), so an
overly broad `include` will upload everything, even if `exclude` would have skipped it.

For the `scopererun` command, these are handled internally and you do not need to set them.
If you are building a custom rerun flow, be aware of this behavior.

## See also

- {doc}`flows` — `ScopeRerunFlow` for programmatic use
- **Dev Guide** > `worknodes` — rehydration constraints (K1, K2, K4, K11)
