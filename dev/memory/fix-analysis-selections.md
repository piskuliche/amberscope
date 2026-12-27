# fix-analysis-selections — worker memory

The default ligand RMSD uses heavy atoms, and the default binding site is whole residues (`injection/spec.py`, `flows/trajectoryanalysis.py`).

## Shipped
- EDIT `src/amberscope/injection/spec.py` — `_ligand_rmsd` selects `(<ligand>) and not name H*`; the binding-site default and `LigandTarget.binding_site_for()` are `(byres (protein and around 5 (<ligand>))) and not name H*`.
- EDIT `src/amberscope/flows/trajectoryanalysis.py` — same two defaults.
- EDIT `docs/user/tutorials/inject-rbfe.md`.
- test `tests/injection/test_spec.py` (1 new), assertions updated in `tests/injection/test_inject.py`, `tests/test_grafts.py`, `tests/docs/test_tutorial_rbfe.py`

## Gotchas & decisions
- Results change. TYK2 ejm31 complex, 100 frames: ligand RMSD mean 0.56 A (32 atoms with hydrogens) becomes 0.28 A (21 heavy atoms); an independent Kabsch fit gives the same 0.28. Binding-site RMSD 1.30 becomes 1.22 A.
- The atom-based `around 5` selection gave partial residues: 22 of 24 binding-site residues were represented by some of their atoms, Arg13 by one. Per-residue RMSF from such a selection is not a residue property.
- The ligand RMSD is fitted on the ligand, so it measures internal shape only. The pose RMSD (ligand heavy atoms after a protein-backbone fit; 0.64 A mean, 1.57 A max on the same frames) needs its own node and artifact, because two `LigandRMSD` nodes would write the same artifact type and collide in the trial collector. (DEFERRED: own branch.)
- (DEFERRED) Hydrogen bonds are reported for protein donors only. amberstudio's `ProteinLigandHBondAnalysis` is a leaf node, so the ligand-donor direction is either a mode on that node or a new amberscope node.
- Several tests used the ligand RMSD node's `.selection` as a probe for "which ligand did this chain get"; they now expect the heavy-atom clause.

## Validation
- 1478 passed, 26 skipped (`pytest -n 12`); `ruff check src tests` clean.

## Promotion candidates
- [SKILL:techlead] Select binding-site residues with `byres`: a distance selection alone returns the atoms inside the cutoff, so per-residue statistics are computed on fragments.
- [SKILL:architect] Two nodes of one class cannot coexist in a preset when they emit the same artifact type: the trial collector and report key on the artifact class, so a second variant of a metric needs its own artifact.
