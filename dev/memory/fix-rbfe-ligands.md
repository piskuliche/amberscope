# fix-rbfe-ligands — worker memory (issue #51; pairs with ATTMOS/amberstudio#261)

On RBFE flows, GraftScopeAnalysis defaults to the L01/L02 ligands, and CBFE legs are refused unless `ligands=` is passed. The rerun runner now reads the failure ledger, because once amberstudio#261 lands, `fails_system=False` failures no longer make `launch` raise.

## Shipped
- EDIT `src/amberscope/grafts.py` — `GraftScopeAnalysis(ligands=None)` (was `()`). In `apply`, `_default_ligands` reads the `role` facet of the production nodes:
  - no role: `()`, which keeps the spec's `resname LIG`;
  - all `Role.BOTH`: `dual_topology_ligands()`;
  - any `SRC`/`DST`: `AttachmentError` naming GraftScopeCBFEAnalysis.

  GraftScopeCBFEAnalysis passes `ligands=()` to its base, because each of its legs is already scoped.
- EDIT `src/amberscope/rerun/runner.py` — `_analyze_one` copies `scheduler.failures` after every launch, and treats the unit as failed or partial whether or not `launch` raised. If the uploader did not complete after a launch that didn't raise, it builds a PipelineRunError itself. Docstrings updated.
- test `tests/test_grafts.py` — new parametrized case `rbfe-default-ligands` (same graph as explicit `dual_topology_ligands()`), plus three tests: `ligands=()` keeps `resname LIG`, the default selects L01/L02, CBFE is refused.
- test `tests/rerun/test_runner.py` — `_FailedNodePipeline.raises`, plus one parametrized test: a launch that doesn't raise still gives a partial unit or a failed one.

## Gotchas & decisions
- A driver that passes `ligands=()` explicitly keeps the old `resname LIG` behaviour on any flow.
- The rerun runner change is backward compatible: an amberstudio without #261 still raises, and that path is unchanged.

## Validation
- 481 rerun/injection/graft tests pass against amberstudio fix-nonfatal-run (origin/dev + #261 fix).

## Promotion candidates
- [SKILL:architect] amberstudio raises PipelineRunError only for failed `fails_system=True` nodes (#261); amberscope code that needs to know about analysis failures must read `scheduler.failures`, not catch the raise — bites rerun/runner-style callers.
