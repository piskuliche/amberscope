# fix-rem-round-trips — worker memory

A round trip is two end-to-end traversals by one walker; the replica-exchange tables report both counts (`analysis/rem.py`, `worknodes/rem.py`).

## Shipped
- EDIT `src/amberscope/analysis/rem.py` — ADD `traversal_count`, `traversals_by_window`; `roundtrip_count` is `traversal_count // 2`; `ReplicaFlow` gains `traversals`, `traversal_rate`; `diffusivity` and `optimal_density` are `nan` where `f_up` does not fall.
- EDIT `src/amberscope/worknodes/rem.py` — `traversals_count` column in the round-trip and convergence CSVs; `traversals`, `traversal_rate` in the summary JSON; `ScopeREMReplicaFlow` docstring says a steep drop marks the bottleneck.
- EDIT `src/amberscope/analysis/schema.py` — declares `traversals_count`.
- EDIT `docs/dev/worknodes.md`, `docs/dev/artifacts.md`.
- test `tests/analysis/test_rem.py` (4 new, 1 renamed), `tests/worknodes/test_rem.py` (1 new, 1 extended)

## Gotchas & decisions
- Results change. `round_trips_count`, `round_trips` and `round_trip_rate` are smaller than in tables written from the one-way count: TYK2 ejm31 ABFE, 36 windows, 20,000 attempts: binder 102 traversals = 40 round trips, complex 8 = 1. An independent parser gives the same four numbers. The sum over walkers of `traversals // 2` is not `total // 2`.
- `analysis/rem.py` now diverges from upstream REMAnalysis in four places (module docstring lists them). Upstream's `roundtrip_count` is this module's `traversal_count`; carry that across by hand on a re-sync.
- Traversal durations are arrival-to-arrival and skip each walker's first traversal, so the traversal-time table has fewer rows than `traversals` (68 against 102 on the binder leg). Definition kept; now documented.
- Checked and left alone: net flux is zero at every boundary by construction (one walker per window), and gross flux per attempt equals the pair acceptance.
- The bottleneck is chosen by `_bottleneck_boundary` (`nanargmax`; `None` when no drop is defined), in both `ScopeREMReplicaFlow` and `ScopeREMSummary`. The summary JSON carries `round_trip_definition` so a file states which definition its round-trip numbers use.

## Validation
- 1481 passed, 26 skipped (`pytest -n 12`); `ruff check src tests` clean.

## Promotion candidates
- [SKILL:integrator] `amberscope.analysis.rem` is vendored from REMAnalysis and diverges from it deliberately (the module docstring lists each divergence); a re-sync must re-apply them — upstream's `roundtrip_count` counts one-way traversals.
- [SKILL:inspector] Validate a derived replica-exchange table against a second parser of the remlog on a real log, not only on synthetic ladders — the synthetic tests asserted the one-way count as the round-trip count.
