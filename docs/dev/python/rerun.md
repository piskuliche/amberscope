# rerun

`amberscope.rerun` is the **read side** of amberstudio's
{py:class}`~amberstudio.worknodes.S3Backup` funnel. A production flow pushes per-trial
trajectories, restarts, mdouts and remlogs to an `s3://…` prefix and then forgets about them;
nothing in amberstudio can point back at that prefix and re-run the analysis. This subpackage can.

The modules are layered bottom-up, and each one is a page section below:

| Module | Responsibility |
|---|---|
| `keys` | Pure functions over the S3 key grammar `S3Backup` writes. Nothing else in the package is below it, and it touches neither network nor filesystem. |
| `index` | Turns a flat object listing into a `BackupIndex` of run groups and their per-trial node directories, with selection filters. |
| `fetch` | Turns a selection into an explicit `DownloadPlan`, executes it, and verifies its own post-condition. |
| `stage` | Materializes the fetched payload as a `Pipeline`-shaped tree: one system directory with an explicit `artifactmap.yaml`, plus a `__trials__` sidecar `Pipeline.scan_system_dirs` never sees. |
| `ligands` | Ligand-scoping policy: the two dual-topology pre-flight guards, and the campaign-sweep leg partitioning. |
| `reap` | Takes the staged tree back off local disk once the analysis is published. |
| `runner` | `S3BackupAnalysisRunner` — the orchestrator: `index()` → `plan()` → `fetch()` → `analyze()`. |

Two design points are worth reading before changing anything here. `fetch` is deliberately
index→plan→fetch rather than a bare prefix download: `S3Mover`'s `include`/`exclude` are
`re.search` **regexes, not globs**, `include` short-circuits `exclude` entirely, and the mechanism
**fails open** — an over-restrictive pattern downloads nothing and reports success. And `reap`
exists because a whole-campaign sweep stages ~90 GB: `--max-total-bytes` refuses to *start* an
oversized sweep but frees nothing once one is running.

`amberscope/__init__.py` does **not** import this package. That barrel documents a strict
`artifacts -> worknodes -> flows -> injection` import order for registry side effects, and `rerun`
registers nothing. Consequently `amberscope.rerun.__all__` is `()` and documenting the package
itself would produce an empty page — so each submodule is documented directly.

For the user-facing narrative see `rerun` in the **User Guide**, and the after-the-fact analysis
tutorial there.

## keys

```{eval-rst}
.. automodapi:: amberscope.rerun.keys
   :no-inheritance-diagram:
```

## index

```{eval-rst}
.. automodapi:: amberscope.rerun.index
   :no-inheritance-diagram:
```

## fetch

```{eval-rst}
.. automodapi:: amberscope.rerun.fetch
   :no-inheritance-diagram:
```

## stage

```{eval-rst}
.. automodapi:: amberscope.rerun.stage
   :no-inheritance-diagram:
```

## ligands

```{eval-rst}
.. automodapi:: amberscope.rerun.ligands
   :no-inheritance-diagram:
```

## reap

```{eval-rst}
.. automodapi:: amberscope.rerun.reap
   :no-inheritance-diagram:
```

## runner

```{eval-rst}
.. automodapi:: amberscope.rerun.runner
   :no-inheritance-diagram:
```
