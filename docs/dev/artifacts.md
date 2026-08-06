# Artifacts reference

This page documents every artifact class available in `amberscope`, grouped by category.

All artifact classes subclass `BaseArtifactFile` or one of its descendants (e.g., `BaseCSVFile`). They are identified globally by the triple `(prefix, suffix, tags)`, which is used by `ArtifactRegistry.create_instance_by_filename` and `artifactmap.yaml`.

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

## H-bond artifacts (from amberstudio)

- `ProteinLigandHBondCSVFile` -- produced by `ProteinLigandHBondAnalysis` (from amberstudio)
- `ProteinLigandHBondBlockSummaryCSVFile`

These are referenced by `ScopeTrialCollector` and are required inputs to `AnalysisHTMLReport`.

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
