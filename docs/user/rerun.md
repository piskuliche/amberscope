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

- `--s3-analysis-url S3_URL` (optional)
  - S3 prefix where results are published. Defaults to `{s3_backup_url}rerun/` to avoid overwriting
    live outputs. Omit this flag to skip uploading.

- `--no-rerun-subprefix`
  - Skip the default `rerun/` sub-prefix on the analysis URL. Use this only if you are
    explicitly publishing to a distinct prefix.

- `--analysis SPEC` (default `default`)
  - Analysis preset. Choose one of:
    - `rmsd` -- ligand/protein/binding-site RMSD (no report, no REM)
    - `contacts` -- protein-ligand contacts
    - `rem` -- replica-exchange diagnostics (REM family only, no trial aggregation)
    - `report` -- per-trial aggregation and HTML dashboard
    - `default` -- RMSD + contacts + report

- `--block-average`
  - Enable block-averaging for compatible analyses (e.g., block-averaged RMSD).

- `--flow-name NAME`
  - Amberstudio flow name (e.g., `abfeproduction`, `cbfeproduction`). Normally recovered
    automatically from the backup script object. Use this if recovery fails or your flow is
    non-standard.

- `--allow-overwrite`
  - Allow the command to publish over existing S3 keys. By default, a pre-flight check aborts
    if the destination prefix already exists.

- `--strict-layout` / `--assume-legacy-layout`
  - If the backup tree predates the new format (before 2026-06-30, commit `b3f1506`), the legacy
    runners that created it can still be used with `assume_legacy_layout=True`. For new backups,
    these flags are rarely needed.

- `--dry-run`
  - Stage and plan analysis but do not execute.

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
