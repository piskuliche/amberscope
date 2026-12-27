# fix-contacts-stride — worker memory

Contacts and bridges are analysed on every frame by default, and the contact summary no longer reports a reader placeholder as an atom list.

## Shipped
- EDIT `src/amberscope/injection/spec.py` — `AnalysisSpec.contacts_step` defaults to 1.
- EDIT `src/amberscope/flows/trajectoryanalysis.py` — `TrajectoryAnalysisFlow(contacts_step=1)` replaces three hard-coded `step=100`.
- EDIT `src/amberscope/worknodes/analysis/prolifcontacts.py`, `src/amberscope/analysis/plot.py` — the `atoms` value is blank for a three-level ProLIF table.
- test `tests/injection/test_spec.py` (1), `tests/flows/test_s3_analysis_wiring.py` (1), `tests/worknodes/test_contact_analysis.py` (1)
- `TrajectoryAnalysisFlow` refuses `contacts_step < 1`; the ProLIF node warns when it is about to analyse more than `MANY_FRAMES_WARNING` (2000) frames and names the knob to raise.

## Gotchas & decisions
- Results change. With a stride of 100, a 100-frame trajectory (the usual ABFE end-window output) gave one analysed frame, so every "occupancy" was 0 or 1 (`n_frames` 1 in the summary). Occupancies from such runs are not comparable with the new default.
- Cost measured on TYK2 ejm31 complex (4,643 protein atoms, 100 frames, 4 cores): ProLIF 36 s at stride 1.
- ProLIF 2.1 writes three header levels (ligand, protein, interaction). `read_table` reads four, and pandas names the missing one `Unnamed: N_level_3`. The four-level layout with a real atoms level still reads as before. (DEFERRED) teaching the `prolif_wide` dialect to count the levels.

## Validation
- 1480 passed, 26 skipped (`pytest -n 12`); `ruff check src tests` clean.

## Promotion candidates
- [SKILL:techlead] A frame stride default must be judged against the shortest trajectory the node will see, not the longest — a fraction over one analysed frame is not an occupancy.
