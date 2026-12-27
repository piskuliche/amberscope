# docs-analysis-reference — worker memory

Adds the per-analysis reference page to the user guide: what each analysis computes, its columns, a worked example and how the number misleads.

## Shipped
- ADD  `docs/user/analyses.md` — RMSD, RMSF, contacts, hydrogen bonds, salt and water bridges, ligand torsions, trial statistics, replica exchange.
- ADD  `docs/user/figures/*.png` — seven figures used by the page.
- EDIT `docs/user/index.md` — page added to the contents.

## Gotchas & decisions
- Worked examples are one TYK2 ABFE (ligand ejm31, three trials per leg, first and last of 36 windows, 100 frames) and, for replica exchange, 12- and 24-window ASFE runs of the same ligand.
- With a reference structure the RMSD nodes choose the pocket atoms in that structure; the RMSF node always uses the first analysed frame, for both the fit and the pocket.
- Not independently recomputed: the reference-structure RMSD values, RMSF and torsions. Recomputed and agreeing: first-frame RMSDs, hydrogen bonds, ProLIF hydrogen-bond occupancy, water bridges, every replica-exchange table.

## Validation
- Docs build with warnings as errors.

## Promotion candidates
- [SKILL:librarian] The per-analysis reference lives in `docs/user/analyses.md`; a change to an analysis's definition, default cutoff or output columns updates that page in the same PR.
