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

- `--group GROUP`
  - Restrict to this `<sysname>-<hash>-<date>` run group; repeatable. Default: every group found.
    Useful for targeting one edge or resuming a partial campaign sweep.

- `--exclude-group GROUP`
  - Skip this run group; repeatable, applied after `--group`. Use it to resume a partial sweep
    without enumerating the edges you want to keep.

- `--trial N` / `--leg LEG`
  - Narrow the rerun by trial or leg; repeatable. `--trial` takes a number, `--leg` takes one of
    `complex`, `binder`, `binder_src`, `binder_dst`.

- `--flow-name NAME`
  - Amberstudio flow name (e.g. `abfeproduction`, `abfeoptproduction`, `rbfeproduction`, `rbfeoptproduction`, `cbfeproduction`, `cbfeoptproduction`). Normally recovered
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

#### Campaign sweeps

- `--auto-legs` / `--no-auto-legs` (default `--auto-legs`)
  - When two or more ligands are selected with a CBFE edge that has single-ligand legs, split the
    sweep into ligand-coherent partitions automatically (default), or refuse with a hard error
    (`--no-auto-legs`). The split allows one invocation to re-analyze every leg and publish to
    non-colliding keys.

- `--max-total-bytes SIZE` (default `50GiB`, `0` = no cap)
  - Abort if the planned aggregate would download more than this. Accepts `50GiB`, `50G`, `50GB`,
    plain bytes, or `0` for no limit. Binary multiples (KiB, MiB, etc.), not decimal. Checked after
    planning all groups and partitions, before any object is fetched, so `--dry-run` reports it.
    A whole-campaign sweep with the default analysis preset is essentially the entire backup
    (~90 GB on a 24-edge CBFE campaign), so this cap is deliberate and checked early.

- `--keep-going` / `--fail-fast` (default auto)
  - When analysing multiple run groups, continue after a unit fails, collecting failures to report
    at the end (`--keep-going`), or stop at the first failure (`--fail-fast`). The default is:
    - `--keep-going` for a multi-group sweep (one bad edge must not discard the others)
    - `--fail-fast` for a single-group run (a user debugging that edge wants to fail where it broke)
    - Counted over **run groups**, not units, so auto-partitioning one edge into three legs stays
      fail-fast when you explicitly name `--group <edge>`.

#### Execution

- `--max-cores N` (default `4`)
  - Scheduler cores. **Do not lower this below `AnalysisSpec.contacts_cores` (4).** The ProLIF
    contacts node that `--analysis default` puts on every *complex* leg declares
    `compute=ResourceRequest(cores=4)`, and the scheduler refuses a request that can never fit its
    `max_cores` — so `--max-cores 1` kills the whole unit with an error ending in:

    ```
    Lower the node's `compute` request or give the scheduler more max_cores/max_gpus.
    ```

    The GPU half of that message is a red herring: it asks for 0 and gets 0. Only the CPU half fails.
    Because `contacts` requires a protein, the failure hits **complex legs only** — every binder leg
    of the same sweep publishes normally, so the run looks partly successful. Raise the flag to give
    ProLIF more concurrency (`--max-cores 12` runs three contacts nodes at once).

- `--link-trajectory {auto,always,never}` (default `auto`)
  - How `ScopeStateSlice` materializes the sliced trajectory.

- `--no-collect` / `--no-report`
  - Skip the trial collector / the trial report.

- `--keep-local`
  - Keep every staged tree under `--out`. By default each group/partition is removed once its
    analysis is verified at the destination — see [Local disk](#local-disk) below.

- `--dry-run`
  - Index and plan only: download nothing, launch nothing. The dual-topology guards, leg
    partitioning, and byte-cap check all run, so this is the cheap way to check an invocation
    before it starts downloading.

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

### CBFE auto-partitioning and single-leg analysis

CBFE is **mixed**: the complex leg carries both ligands, but `binder_src` and `binder_dst` each hold
only one. By default, `scopererun` automatically splits such a selection into ligand-coherent
partitions, so one invocation re-analyzes every leg and publishes to non-colliding keys.

```bash
# ✅ RECOMMENDED: auto-partition the CBFE edge into three separate pipelines
# One invocation, three outputs under rerun/, rerun_binder_src/, and rerun_binder_dst/
scopererun s3://bucket/cbfe-backup --out ./stage \
  --s3-analysis-url s3://bucket/analysis \
  --dual-topology
  # By default --max-total-bytes is 50GiB; a whole-campaign sweep may require --max-total-bytes 0
  # Peak local disk is one partition, not the whole sweep -- see "Local disk" below
```

The partitioning is transparent: each partition gets its own staging directory and sub-prefix suffix,
so the collector and reporter node ids (`scope_trial_collect` / `scope_trial_report`) do not collide.
The `--rerun-subprefix` flag becomes the **base**, and each partition appends its own suffix:

```
--rerun-subprefix rerun     # default
  -> rerun/                 # complex leg
  -> rerun_binder_src/      # binder_src leg
  -> rerun_binder_dst/      # binder_dst leg
```

If you need to analyze the legs manually (one at a time, or with different analysis presets),
disable auto-partitioning and run them separately with distinct `--rerun-subprefix` values:

```bash
# Run 1: analyze the complex leg with both ligands
scopererun s3://bucket/cbfe-backup --out ./stage1 \
  --s3-analysis-url s3://bucket/analysis \
  --rerun-subprefix "rerun" \
  --leg complex \
  --dual-topology

# Run 2: analyze binder_src with just lig1, using a distinct subprefix
scopererun s3://bucket/cbfe-backup --out ./stage2 \
  --s3-analysis-url s3://bucket/analysis \
  --rerun-subprefix "rerun_binder_src" \
  --no-auto-legs \
  --leg binder_src \
  --ligand "lig1=resname L01"

# Run 3: analyze binder_dst with just lig2, using another distinct subprefix
scopererun s3://bucket/cbfe-backup --out ./stage3 \
  --s3-analysis-url s3://bucket/analysis \
  --rerun-subprefix "rerun_binder_dst" \
  --no-auto-legs \
  --leg binder_dst \
  --ligand "lig2=resname L02"
```

### Guards and escape hatches

Two preflight guards prevent wrong combinations:

**Guard A: "2+ ligands on a single-ligand leg"** — By default (with `--auto-legs` on), this condition
triggers an automatic partitioning into ligand-coherent runs instead of raising: the complex leg and
all dual-topology legs keep both ligands, while `binder_src` keeps ligand 1 and `binder_dst` keeps
ligand 2 (matched positionally). Each partition publishes to its own sub-prefix.

If you pass `--no-auto-legs`, the command raises immediately with the same error message as before,
restoring the pre-sweep behavior. This is useful when you are building a custom flow that cannot split.

**Guard B: "Edge without ligands"** — Raises if the system name is an edge (contains `~`) and you have
not specified any ligands, while a per-ligand analysis factory would actually be built. The check
respects environment gating: `--leg binder --analysis contacts` does **not** fire, because `_contacts`
requires protein+ligand and the ligand-only binder environment drops it. You can opt out with
`--allow-pooled-ligands` to analyse the edge with one pooled, unlabeled series (every per-ligand
metric stays in the output, labeled with the shared `ligand_selection` default of `"resname LIG"`).

```bash
# Auto-partition by default (new)
scopererun s3://bucket/cbfe-backup --out ./stage \
  --dual-topology

# Raises on --dry-run before any download (guard B)
scopererun s3://bucket/rbfe-backup --out ./stage --dry-run
# Error: "ejm31~jmc27 is a dual-topology edge ... and 5 ligand-scoped analysis/analyses would run
# without a ligand selection"

# Opt out of Guard B: analyse the edge with one pooled series (all metrics pooled, unlabeled)
scopererun s3://bucket/rbfe-backup --out ./stage \
  --allow-pooled-ligands

# Opt in to Guard A's hard error (pre-sweep behavior)
scopererun s3://bucket/cbfe-backup --out ./stage \
  --dual-topology \
  --no-auto-legs
# Error: "2 ligands were requested, but the selection includes single-ligand leg(s): binder_src, binder_dst"

# Opt in to Guard B: provide the ligands
scopererun s3://bucket/rbfe-backup --out ./stage \
  --dual-topology
```

## Backup node-id conventions

The stager reconstructs amberstudio flow node ids from the S3 backup tree. Two conventions exist,
depending on the flow that created the backup:

### Convention A (flow name in node id)

Used by `abfernaion`, `cbfeproduction`, and `cbfeoptproduction`:

```
endpoint_complexfilter_t{trial}_{flow_name}
endpoint_binder_srcfilter_t{trial}_{flow_name}
endpoint_binder_dstfilter_t{trial}_{flow_name}
filter_complex_shifted_rst7_backup_t{trial}_{flow_name}
filter_binder_src_shifted_rst7_backup_t{trial}_{flow_name}
filter_binder_dst_shifted_rst7_backup_t{trial}_{flow_name}
filter_complex_rst7_backup_t{trial}_{flow_name}
filter_binder_src_rst7_backup_t{trial}_{flow_name}
filter_binder_dst_rst7_backup_t{trial}_{flow_name}
filterout_complex_trajs_backup_t{trial}_{flow_name}
filterout_binder_src_trajs_backup_t{trial}_{flow_name}
filterout_binder_dst_trajs_backup_t{trial}_{flow_name}
```

Flow name is **recovered from the node id itself** (e.g., `cbfeproduction` or `cbfeoptproduction`).
The `_shifted_rst7_backup` variant (new in `cbfeoptproduction`) backs up the restart files that
`LambdaAnnihilationShift` produces; they are an alternative to the standard `_rst7_backup` restart.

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
  scopererun-scope_s3_analysis-jmc28-a1b2c3d4-2024-08-11.py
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

Every uploaded object carries metadata markers (queryable via S3 HEAD requests):

- `amberscope-rerun=1` -- marks this as a rerun (vs a live run)
- `amberscope-rerun-source` -- the source S3Backup URL
- `amberscope-rerun-group` -- the source run-group name (e.g., `jmc28-a1b2c3d4-2024-08-11`)
- `amberscope-rerun-executed-at` -- date of the rerun (YYYY-MM-DD)
- `amberscope-rerun-flow-name` -- the reconstructed or supplied flow name (e.g., `cbfeoptproduction`)
- `amberscope-rerun-flow-name-source` -- where the flow name came from (e.g., `backup`, `cli`, or `live_run`)

These are invisible to the key grammar but queryable via S3 HEAD requests or batch operations,
so a downstream reader can distinguish reruns from live analyses without changing the key names.

(local-disk)=
## Local disk

`--out` is scratch space, not an output directory. Each group/partition is staged there, analyzed,
and then **removed** — so peak local usage is one unit, not the whole sweep. On a 24-edge CBFE
campaign that is the difference between ~1 GB and the ~90 GB the whole backup occupies.

`--max-total-bytes` does not do this job: it refuses to *start* an oversized sweep, and frees
nothing once one is running.

### What gets removed, and when

The staged tree has two halves, and they are treated differently:

| | Removed | Why |
|---|---|---|
| `__trials__/` (everything downloaded) | **always** | A verbatim copy of the source backup. Re-derivable by re-running, so there is never a reason to keep it. |
| Everything else (the analysis output) | only once **verified** in S3 | Removing an unpublished result would destroy the only copy of it. |

"Verified" means two things: the unit's S3 analysis uploader ended `COMPLETED`, and the
destination prefix was listed and every uploading node's directory was found there. The listing is
not optional bookkeeping: `fails_system` is off for every analysis node, so one that fails does not
stop the uploader, which then completes without that node's directory.

When any node fails, `Pipeline.launch` raises `PipelineRunError` after the whole DAG has run.
`scopererun` catches it and reads the scheduler's failure ledger:

- the uploader **completed**, or there is none (no `--s3-analysis-url`) — the unit produced a
  *partial* analysis. It is reported with a `partial:` block listing each failed node, and
  `scopererun` exits `1`;
- the uploader **failed or was cancelled** — the unit failed, exactly as if it had raised anything
  else.

So the analysis output is **kept** when:

- no `--s3-analysis-url` was given — nothing was published, so `--out` holds the only copy;
- a node's directory was missing at the destination — an `ERROR` names exactly which ones, and the
  tree is the evidence;
- the uploader did not complete, or the unit failed — under `--keep-going` its downloads still go,
  but its output and logs stay;
- `--fail-fast` re-raised — nothing is reaped at all, because you are debugging that unit;
- `--keep-local` was passed.

`--out` itself is never removed, and neither is anything above it. Empty run-group directories are
pruned, so after a clean sweep `--out` is empty.

Each unit's line in the summary says which happened:

```
jmc28-a1b2c3d4-2026-06-30: 2 trial(s), flow name 'abfeproduction' (from script_object),
  removed /scratch/stage/jmc28-a1b2c3d4-2026-06-30 (freed 3.7 GiB),
  published to s3://bucket/analysis/rerun/jmc28-a1b2c3d4-2026-06-30
```

### Consequence: a reaped unit cannot be resumed

Deleting the tree makes that unit's checkpoint unresumable — the staged trajectories are gone, and
`ScopeRerunSource` re-materializes from them on every launch. This costs nothing in practice, since
`scopererun` ignores checkpoints anyway and a re-invocation re-downloads and re-runs from scratch.
If you see

```
<node id> cannot read its staged trial directory: <path> does not exist.
```

it means something is pointing at an already-reaped tree; re-run the group, or use `--keep-local`
if you need the tree to persist between invocations.

### Inspecting a staged tree

```bash
# Keep everything, e.g. to look at a node's work_dir or its node.log
scopererun s3://bucket/backup --out ./stage \
  --s3-analysis-url s3://bucket/analysis \
  --group jmc28-a1b2c3d4-2026-06-30 \
  --keep-local
```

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
