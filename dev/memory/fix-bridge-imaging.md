# fix-bridge-imaging — worker memory

Bridge analyses measure minimum-image distances, and salt bridges are limited to charged groups (`worknodes/analysis/bridges.py`, plus a warning in `prolifcontacts.py`).

## Shipped
- EDIT `src/amberscope/worknodes/analysis/bridges.py` — `box=` on every `distance_array`; salt-bridge protein defaults name charged side-chain atoms; `ligand_charge_threshold` picks the ligand role from its net charge; water-bridge loop only measures protein distances for waters already next to the ligand; ADD `split_image_frames`.
- EDIT `src/amberscope/worknodes/analysis/prolifcontacts.py` — warns when ligand and protein are stored in different periodic images.
- EDIT `docs/dev/worknodes.md` — definitions of both bridges.
- test `tests/worknodes/test_contact_analysis.py` (8 new tests, on a real in-memory MDAnalysis universe with a truncated-octahedron box)

## Gotchas & decisions
- Results change. On a wrapped pmemd trajectory (TYK2 ejm31 complex, 100 frames) the water-bridge table goes from 24 rows to 822; an independent minimum-image count gives the same 822 (frame, water) pairs. Water-bridge tables written without the box are undercounts.
- The same ligand (net charge 0) had 2 salt-bridge rows, one to a Glu backbone O; it now has none.
- A truncated octahedron needs more than the 27 nearest cells in a brute-force image search (the stored lattice vectors are not reduced); +/-3 cells reproduced MDAnalysis exactly, +/-1 and +/-2 did not. Use `distance_array(box=...)`, not a hand-rolled search.
- (DEFERRED) `WatPocket` hands the files to the external `watpocket` package; whether that package images waters is not checked here.
- A zwitterionic ligand gets an empty salt-bridge table by default. That is deliberate: name-based selections cannot tell its charged groups from its neutral N/O atoms.

## Validation
- 1485 passed, 26 skipped (`pytest -n 12`); `ruff check src tests` clean.

## Promotion candidates
- [SKILL:techlead] Any distance between solute and solvent atoms read from a trajectory must pass the frame box (`distance_array(..., box=ts.dimensions)`) — engines wrap each molecule into the primary cell, so the waters nearest the solute are usually stored a lattice vector away.
- [SKILL:inspector] Test geometric analyses on a real in-memory `MDAnalysis.Universe` with a triclinic box and an atom displaced by lattice vectors, not only on fake universes keyed on selection strings — the fakes cannot see a missing `box=`.
