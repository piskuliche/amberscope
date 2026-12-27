# feat-local-rerun — worker memory

Adds a public one-call way to re-analyse a finished run whose files are on local disk.

## Shipped
- ADD  `src/amberscope/rerun/local.py` — `LocalTrial` and `local_rerun_pipeline(sysname, trials, out=, spec=, states=, ...)`: seeds the system directory, builds one `ScopeRerunSource` per trial folder, wires `ScopeRerunFlow`, returns a `Pipeline`.
- EDIT `docs/user/tutorials/after-the-fact.md` — the local route leads with the helper; the hand-wired `ScopeRerunFlow` example stays below it.
- test `tests/rerun/test_local.py` (5 tests)

## Gotchas & decisions
- A local rerun previously needed two private staging helpers (`_seed_system_dir`, `write_artifact_map`) because `Pipeline` refuses a system directory with no declared starting artifact.
- `ScopeRerunFlow` attaches every factory to every source, so a replica-exchange spec on a trial without an exchange log builds nodes whose input never arrives; the helper refuses that combination up front.
- `classify_file` took a production trial's per-window reference (`complexref_x_0.00000.rst7`) for a window restart and `write_artifact_map` then refused the folder; the `ref` stem now decides first. With the reference present the RMSD nodes measure from it (frame 0 is non-zero); without it they fall back to the first frame, so the two reruns give different numbers (TYK2 decoupled pose RMSD, three trials: 3.53 / 3.45 / 3.28 A from the reference, 5.07 / 3.51 / 2.82 A from the first frame).
- Node ids are `t<trial>_<leg>_<flow_name>` (default `flow_name="abfe"`); the analysis folder names follow from them.

## Validation
- 5 new tests; full suite and `ruff check` clean. Real run: six TYK2 ABFE trials (3 complex, 3 ligand-only), default + replica-exchange spec, through the helper on 8 cores.

## Promotion candidates
- [SKILL:user] Re-analyse a finished run from local files with `amberscope.rerun.local.local_rerun_pipeline`; use `scopererun` only for an S3 backup — one folder per trial with parm7, window trajectories and the exchange log.
- [SKILL:techlead] `ScopeRerunFlow` does not filter replica-exchange factories by a source's `exchange` flag — callers must not pair a rem spec with a source that has no exchange log.
