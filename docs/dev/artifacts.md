# Artifacts reference

This page documents every artifact class available in `amberscope`, grouped by category.

All artifact classes subclass `BaseArtifactFile` or one of its descendants (e.g., `BaseCSVFile`). They are identified globally by the triple `(prefix, suffix, tags)`, which is used by `ArtifactRegistry.create_instance_by_filename` and `artifactmap.yaml`.

## Filename grammar

Every analysis output is named `{prefix}[@{label}][_{sysname}][_{discriminator}]{suffix}`.

`prefix` and `suffix` come from the artifact class and are immutable. `@{label}` is the optional
**analysis label**: a per-instance discriminator, set through a worknode's `analysis_label=`
argument, that lets several sibling nodes of one system emit the same artifact class without
colliding — the dual-topology RBFE case, where each of two ligands gets its own
`ligand-rmsd@lig1.dat` / `ligand-rmsd@lig2.dat`.

The separator is `@` rather than `_` because `_` already delimits the sysname and discriminator
slots; a `_`-delimited label would be indistinguishable from a sysname. Labels are validated as
**alphanumerics and `-` only** — no `_`, and no `@`. The underscore is excluded because a label
sits *before* the sysname slot, so a reader recovering it has to stop at the first `_`:
`ligand-rmsd@lig_1.dat` would otherwise mean either label `lig_1` or label `lig` with sysname `1`,
and `lig_1`/`lig_2` would both publish the metric `ligand-rmsd@lig` and be pooled. Every accepted
label therefore round-trips exactly through a filename.

`(prefix, suffix)` is unchanged by either slot, so `ArtifactRegistry.create_instance_by_filename`
still resolves a decorated name back to its class. The label is read back with
`amberscope.analysis.schema.analysis_label_for(path, prefix)` and becomes part of the metric name,
`{prefix}[@{label}][:{metric}]`.

## Trial aggregation artifacts

These are *new* amberscope classes, so they follow the `Scope*` naming rule and use `scope-*` prefixes.

### ScopeTrialSummaryCSV

- **Class:** `amberscope.artifacts.analysis.trialsummary.ScopeTrialSummaryCSV`
- **Prefix/suffix/tags:** `scope-trial-summary` / `.csv` / `("scope", "trial", "summary")`
- **Schema:** `env,trial,stage,lambda,metric,frame,time_ps,value`
- **Produced by:** `ScopeTrialCollector`
- **Used by:** `ScopeTrialReport`
- **Description:** Long-format per-trial analysis series. One row per observation across all trials, environments, and metrics. Suitable for downstream statistical analysis or plotting.

### ScopeTrialStatsCSV

- **Class:** `amberscope.artifacts.analysis.trialsummary.ScopeTrialStatsCSV`
- **Prefix/suffix/tags:** `scope-trial-stats` / `.csv` / `("scope", "trial", "stats")`
- **Schema:** `env,trial,stage,lambda,metric,n,mean,std,sem,ci_low,ci_high,trial_spread_std,trial_spread_range`
- **Produced by:** `ScopeTrialCollector`
- **Used by:** Analysis or reporting
- **Description:** Per-(trial, metric) aggregate statistics computed from the summary rows. Includes confidence intervals and trial-to-trial spread measures.

### ScopeTrialReportHTML

- **Class:** `amberscope.artifacts.analysis.trialsummary.ScopeTrialReportHTML`
- **Prefix/suffix/tags:** `scope-trial-report` / `.html` / `("scope", "trial", "report", "html")`
- **Produced by:** `ScopeTrialReport`
- **Description:** Self-contained interactive plotly HTML dashboard. Renders metric traces per trial with downsampling for performance.

### ScopeAnalysisManifestJSON

- **Class:** `amberscope.artifacts.analysis.manifest.ScopeAnalysisManifestJSON`
- **Prefix/suffix/tags:** `scope-manifest` / `.json` / `("scope", "manifest")`
- **Produced by:** All analysis worknodes
- **Description:** Machine-readable description of one analysis work node's outputs. Embeds the output filenames, artifact classes, encoding, column descriptions, and trial-metric flags.

## Trajectory analysis artifacts (migrated from amberstudio)

These classes were moved from amberstudio. They keep their original names, prefixes, suffixes, and tags to maintain compatibility with `ArtifactRegistry.create_instance_by_filename` and existing `artifactmap.yaml` files. Renaming would break filename-driven resolution.

### Contact analysis

**ProLIFContactsCSVFile**
- **Prefix/suffix/tags:** `prolif-contacts` / `.csv` / `("contacts", "prolif")`
- **Produced by:** `ProteinLigandContacts`
- **Used by:** `ContactFrequencySummary`, `ContactBarcodePlot`, `AnalysisHTMLReport`
- **Description:** ProLIF fingerprints; one row per frame, one column per contact type.

**ContactFrequencySummaryCSVFile**
- **Prefix/suffix/tags:** `contact-frequency-summary` / `.csv` / `("contacts", "summary")`
- **Produced by:** `ContactFrequencySummary`
- **Used by:** `AnalysisHTMLReport`

**ContactFrequencyBlockSummaryCSVFile**
- **Prefix/suffix/tags:** `contact-frequency-block-summary` / `.csv` / `("contacts", "summary", "block")`
- **Produced by:** `ContactFrequencySummary`
- **Used by:** `AnalysisHTMLReport`

**ContactBarcodePlotPNG**
- **Prefix/suffix/tags:** `contact-barcode` / `.png` / `("contacts", "plot")`
- **Produced by:** `ContactBarcodePlot`
- **Description:** Matplotlib heatmap of contact frequencies over time.

### Bridge analysis

**ProteinLigandSaltBridgeCSVFile**
- **Prefix/suffix/tags:** `protein-ligand-salt-bridges` / `.csv` / `("saltbridge", "protein", "ligand")`
- **Produced by:** `ProteinLigandSaltBridgeAnalysis`
- **Used by:** `AnalysisHTMLReport`

**ProteinLigandWaterBridgeCSVFile**
- **Prefix/suffix/tags:** `protein-ligand-water-bridges` / `.csv` / `("water", "bridge", "protein", "ligand")`
- **Produced by:** `ProteinLigandWaterBridgeAnalysis`
- **Used by:** `AnalysisHTMLReport`

### Dihedral analysis

**LigandRotatableBondDihedralsCSVFile**
- **Prefix/suffix/tags:** `ligand-rotatable-bond-dihedrals` / `.csv` / `("ligand", "dihedral", "torsion")`
- **Produced by:** `LigandRotatableBondDihedrals`
- **Used by:** `AnalysisHTMLReport`

**LigandRotatableBondDihedralDiagramsCSVFile**
- **Prefix/suffix/tags:** `ligand-rotatable-bond-dihedral-diagrams` / `.csv` / `("ligand", "dihedral", "diagram")`
- **Produced by:** `LigandRotatableBondDihedrals`
- **Used by:** `AnalysisHTMLReport`

### Report

**AnalysisReportHTML**
- **Prefix/suffix/tags:** `analysis-report` / `.html` / `("analysis", "html", "report")`
- **Produced by:** `AnalysisHTMLReport`
- **Description:** Interactive plotly HTML combining all analysis outputs.

**ProLIFLigNetworkHTML**
- **Prefix/suffix/tags:** `prolif-lignetwork` / `.html` / `("contacts", "prolif", "html")`
- **Produced by:** `ProteinLigandContacts`

## Pocket hydration artifacts (migrated from amberstudio)

These classes were moved from amberstudio along with `Watpocket`.

### WatpocketCSVFile

- **Class:** `amberscope.artifacts.analysis.csvfile.WatpocketCSVFile`
- **Prefix/suffix/tags:** `watpocket` / `.csv` / `()`
- **Produced by:** `Watpocket`
- **Used by:** `AnalysisHTMLReport` (optional input)
- **Description:** Water penetration statistics into protein pockets.

### WatpocketDrawPDB

- **Class:** `amberscope.artifacts.analysis.misc.WatpocketDrawPDB`
- **Prefix/suffix/tags:** `watpocket` / `.pdb` / `()`
- **Produced by:** `Watpocket`
- **Intentionally undecorated:** This class is **not** decorated with `@fileartifact`. Its `(prefix, suffix)` pair is resolved explicitly by `Watpocket._run()`, not by filename lookup. Decorating it would register a second `watpocket`-prefixed artifact and break resolution.

## RMSD/RMSF artifacts (from amberstudio)

These are produced by amberstudio RMSD/RMSF nodes, which are imported by amberscope's `AnalysisSpec` factories:

- `LigandRMSDDataFile`, `LigandRMSDBlockSummaryCSVFile`
- `ProteinRMSDDataFile`, `ProteinRMSDBlockSummaryCSVFile`
- `BindingSiteRMSDDataFile`, `BindingSiteRMSDBlockSummaryCSVFile`
- `BindingSiteRMSFCSVFile`, `BindingSiteRMSFBlockSummaryCSVFile`

These are referenced by `ScopeTrialCollector` so they are aggregated correctly into trial summaries.

## Ligand pose RMSD artifacts

New amberscope classes (`Scope*`, `scope-*` prefixes), in `src/amberscope/artifacts/analysis/rmsd.py`.

### ScopeLigandPoseRMSDDataFile

- **Class:** `amberscope.artifacts.analysis.rmsd.ScopeLigandPoseRMSDDataFile`
- **Prefix/suffix/tags:** `scope-ligand-pose-rmsd` / `.dat` / `("scope", "rmsd", "ligand", "pose")`
- **Schema:** `frame time_ps ligand_pose_rmsd_angstrom` (whitespace `.dat`, like the amberstudio RMSD series)
- **Produced by:** `ScopeLigandPoseRMSD`
- **Used by:** `ScopeTrialCollector`, `AnalysisHTMLReport`, `ScopeS3AnalysisBackup`
- **Description:** Ligand heavy-atom RMSD after fitting each frame on the protein backbone, so it measures the ligand's displacement in the pocket. `LigandRMSDDataFile` is fitted on the ligand itself and measures only its internal shape.

### ScopeLigandPoseRMSDBlockSummaryCSVFile

- **Class:** `amberscope.artifacts.analysis.rmsd.ScopeLigandPoseRMSDBlockSummaryCSVFile`
- **Prefix/suffix/tags:** `scope-ligand-pose-rmsd-block-summary` / `.csv` / `("scope", "rmsd", "ligand", "pose", "block")`
- **Produced by:** `ScopeLigandPoseRMSD` with `block_average=True`
- **Used by:** `AnalysisHTMLReport`, `ScopeS3AnalysisBackup`
- **Description:** Block-averaged summary of the ligand pose RMSD, one row per block of frames, in the same columns as the amberstudio RMSD block summaries.

## H-bond artifacts (from amberstudio)

- `ProteinLigandHBondCSVFile` -- produced by `ProteinLigandHBondAnalysis` (from amberstudio)
- `ProteinLigandHBondBlockSummaryCSVFile`

These are referenced by `ScopeTrialCollector` and are required inputs to `AnalysisHTMLReport`.

## Replica-exchange artifacts

Outputs of the `ScopeREM*` work nodes, which read an Amber `Remlog` and replay its accepted swaps.
**Every one is `row_scope="reduction"`**: a remlog has no trajectory frames, so these tables carry
no `frame`/`time_ps` pair and never reach `ScopeTrialCollector`. See
[Replica-exchange outputs](load_and_plot.md) for why.

The raw replay, in `DIALECT_WIDE_MATRIX` (one header row, leading index column — not the four-level
ProLIF format):

- `ScopeREMWalkerTrajectoryCSV` (`scope-rem-walker-trajectory`, `.csv`) -- window occupied at each
  exchange by each walker
- `ScopeREMAcceptanceMatrixCSV` (`scope-rem-acceptance-matrix`, `.csv`) -- per-window accept/reject,
  aligned with the **pre-swap** occupancy of the trajectory's matching row

The derived diagnostics, all plain CSV:

| Artifact | Prefix | Reports |
|---|---|---|
| `ScopeREMDiffusionCSV` | `scope-rem-diffusion` | squared displacement from each walker's start |
| `ScopeREMOccupancyCSV` | `scope-rem-occupancy` | occupancy profile per starting window |
| `ScopeREMExchangeAcceptanceCSV` | `scope-rem-exchange-acceptance` | `P(accept \| walker, window)` and its attempt counts |
| `ScopeREMExchangeFluxCSV` | `scope-rem-exchange-flux` | per-window rate constants, per-boundary walker flux |
| `ScopeREMReplicaFlowCSV` | `scope-rem-replica-flow` | Trebst–Troyer `f(lambda)` and the suggested window density |
| `ScopeREMRoundTripCSV` | `scope-rem-round-trip` | one-way end-to-end traversals (`traversals_count`) and there-and-back round trips (`round_trips_count`) per starting window |
| `ScopeREMTraversalTimeCSV` | `scope-rem-traversal-time` | arrival-to-arrival durations between the two ends, one row per traversal after a walker's first |
| `ScopeREMConvergenceCSV` | `scope-rem-convergence` | replica flow recomputed per block, as a stationarity check |
| `ScopeREMWalkerDriftCSV` | `scope-rem-walker-drift` | per-`(walker, window)` net drift `k_up - k_down` |

And two opaque outputs:

- `ScopeREMSummaryJSON` (`scope-rem-summary`, `.json`) -- headline metrics. Opaque by declaration,
  so it carries no columns or metrics: the tabular content lives in the CSVs above.
- `ScopeREMReportHTML` (`scope-rem-report`, `.html`) -- the dashboard, per *target* rather than per
  `(target, window)`, because a remlog describes one whole `LambdaMDRun`.

Three units were added to the vocabulary for this family: `per_attempt` and `per_ps` for rate
constants (a first-order rate is 1/time, which nothing in the original eight could express) and
`attempt` for a duration on the exchange axis. `ScopeREMExchangeFluxCSV` leaves `k_up` blank at the
top window and `k_down` at the bottom: there is no boundary beyond either end.

## Artifact registration and naming rules

### New artifacts (Scope*)

When adding a new artifact to amberscope:

1. Decorate with `@fileartifact`
2. Subclass an amberstudio `Base*` class (e.g., `BaseCSVFile`, `BasePNGFile`)
3. Name the class `Scope*` (e.g., `ScopeMyResult`)
4. Use a `scope-*` prefix
5. Include `"scope"` in the tags tuple

Example:

```python
from amberstudio.artifacts.artifactsdecorators import fileartifact
from amberstudio.artifacts.analysis.csvfile import BaseCSVFile

@fileartifact
class ScopeMyResultCSV(BaseCSVFile):
    prefix: str = "scope-my-result"
    suffix: str = ".csv"
    tags: tuple[str, ...] = ("scope", "my", "result")
```

### Moved artifacts

Classes moved from amberstudio or ideayacustom deliberately keep their original names and `(prefix, suffix, tags)` identity. This is critical because the triple is used by `ArtifactRegistry.create_instance_by_filename` to instantiate artifacts from filesystem paths. Renaming would:

- Break existing `artifactmap.yaml` files
- Cause filename-driven lookup to fail
- Make old pickled checkpoints unloadable

The global namespace is flat and collision-free only because:
1. New amberscope classes use `Scope*` / `scope-*` prefixes
2. Moved classes are never renamed
3. The same class name or `(prefix, suffix, tags)` triple never appears twice

An `amberstudio` installation that still defines `ProteinLigandContacts` et al. crashes at import time when installed alongside amberscope.

## See also

- {doc}`worknodes` -- which worknodes produce/consume which artifacts
- **User Guide** > `flows` -- preset flows and how to list them
