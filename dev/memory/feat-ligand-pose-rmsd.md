# feat-ligand-pose-rmsd — worker memory

Adds `ScopeLigandPoseRMSD`, a ligand heavy-atom RMSD fitted on the protein backbone (the "pose"
RMSD), to `AnalysisSpec.rmsd()` and `AnalysisSpec.default()`, beside the self-fitted `LigandRMSD`.

## Shipped
- ADD  `src/amberscope/worknodes/analysis/poses.py` — `ScopeLigandPoseRMSD` (subclass of amberstudio `BaseMaskedRMSD`)
- ADD  `src/amberscope/artifacts/analysis/rmsd.py` — `ScopeLigandPoseRMSDDataFile` (`scope-ligand-pose-rmsd`, `.dat`) and `ScopeLigandPoseRMSDBlockSummaryCSVFile`
- EDIT `src/amberscope/injection/spec.py` — `_ligand_pose_rmsd` factory (`@per_ligand`, `@requires("protein", "ligand")`), second in `.rmsd()` (4 factories) and `.default()` (6 + 2 derived); doctests and cost arithmetic (default ABFE: 80 slices + analysis nodes)
- EDIT `src/amberscope/injection/inject.py` — module docstring cost arithmetic
- EDIT `src/amberscope/analysis/{schema,plot}.py`, `worknodes/{trialcollect,s3analysis}.py`, `worknodes/analysis/report.py`, both `__init__.py` — registrations for the new artifact pair
- EDIT docs: `docs/user/{injection,quickstart,flows}.md`, `docs/user/tutorials/{inject-abfe,inject-rbfe,inject-cbfe,rem-diagnostics}.md`, `docs/dev/{worknodes,artifacts,load_and_plot,extension-points}.md`
- test `tests/worknodes/test_ligand_pose_rmsd.py` (1 numerical test on an in-memory MDAnalysis universe)
- test `tests/injection/test_spec.py` (factory build test, two env-gating tests, capability and per-ligand parametrizations extended); expected counts updated across `tests/injection/`, `tests/docs/`, `tests/flows/test_mdanalysis.py`, `tests/analysis/`, `tests/test_registry.py`
- The node warns (it does not correct) when the ligand and the fitted atoms are stored in different periodic images, reusing `split_image_frames` from the bridges module.

## Gotchas & decisions
- Measured on one ABFE complex trajectory: the self-fitted heavy-atom ligand RMSD is 0.28 Å mean, while the pose RMSD is 0.63 Å mean / 1.57 Å max in the coupled window; in the decoupled window it is 1.40 Å vs 5.07 Å (max 7.77 Å). The self-fitted number hides the ligand drifting in the pocket.
- A second `LigandRMSD` node (with `fit_selection` set to the protein) could not be used: `ScopeTrialCollector`, `AnalysisHTMLReport` and `ScopeS3AnalysisBackup` all key on the artifact class, so two `LigandRMSD` nodes in one chain write the same artifact type and cannot be told apart downstream. Hence a new node class with its own artifacts.
- New amberscope node and artifact classes must be `Scope`-prefixed, use a `scope-` file prefix and carry a `scope` tag; `tests/test_registry.py` enforces it.
- `InjectionResult.skipped` has one entry per *target*, not per (target, window): gating depends only on the environment. The ABFE tutorial and its guard test previously described the 14 entries as "targets x windows x seven", which does not multiply out; now stated as 2 binder targets x 8 gated factories = 16.
- `BaseMaskedRMSD` builds two universes (trajectory and reference) from `mda.Universe`; a test that monkeypatches `amberstudio.worknodes.analysis.rmsd.mda.Universe` patches the shared `MDAnalysis` module, so capture the real class first and return a fresh copy per call. `rms.RMSD` needs a `masses` topology attribute even for unweighted fits.

## Validation
- `ruff check src tests` clean; `pytest -n 12 -q` green (see PR for the final count).

## Promotion candidates
- [SKILL:techlead] New amberscope WorkNode/artifact classes are `Scope*`-named with a `scope-` file prefix and a `scope` tag — `tests/test_registry.py` fails otherwise.
- [SKILL:architect] The trial collector, the per-system report and the S3 upload list key on the artifact class, so a second instance of an existing analysis node with different parameters in one chain is indistinguishable downstream — add a new node class with its own artifacts instead.
- [SKILL:inspector] To unit-test a `BaseMaskedRMSD` subclass numerically, build an in-memory `Universe.empty(...)` + `MemoryReader` (with `masses`) and monkeypatch `amberstudio.worknodes.analysis.rmsd.mda.Universe` with a factory returning a fresh copy per call (it is called twice); capture the real `mda.Universe` before patching, since the patch hits the shared module.
- [SKILL:historian] Ligand RMSD fitted on the ligand only measures internal shape (0.28 Å mean on an ABFE complex run where the protein-fitted pose RMSD reached 1.57 Å coupled / 7.77 Å decoupled); the pose RMSD was added for that reason.
