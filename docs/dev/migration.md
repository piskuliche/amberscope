# Migration guide: what moved where

This page documents the changes made during the split of analysis code from amberstudio and ideayacustom into amberscope, along with import-path migrations.

## Overview

The move happened in stages to reduce coordinated releases and dependency footprint:

1. **Stage 1:** Five trajectory-analysis worknodes + artifacts moved from amberstudio to amberscope
2. **Stage 2:** `ScopeStateSlice` (adapter) added to amberscope
3. **Stage 3:** `inject_analysis()` (DAG injector) added to amberscope
4. **Stage 4:** `Watpocket` moved from amberstudio; `TrajectoryAnalysisFlow` + runners moved from ideayacustom

## Before and after: import paths

### Contact analysis

**Before (amberstudio):**
```python
from amberstudio.worknodes.analysis.prolifcontacts import ProteinLigandContacts
from amberstudio.artifacts.analysis.csvfile import ProLIFContactsCSVFile
```

**After (amberscope):**
```python
from amberscope.worknodes import ProteinLigandContacts
from amberscope.artifacts.analysis.csvfile import ProLIFContactsCSVFile
```

### Bridge analysis

**Before (amberstudio):**
```python
from amberstudio.worknodes.analysis.bridges import (
    ProteinLigandSaltBridgeAnalysis,
    ProteinLigandWaterBridgeAnalysis,
)
from amberstudio.artifacts.analysis.csvfile import (
    ProteinLigandSaltBridgeCSVFile,
    ProteinLigandWaterBridgeCSVFile,
)
```

**After (amberscope):**
```python
from amberscope.worknodes import (
    ProteinLigandSaltBridgeAnalysis,
    ProteinLigandWaterBridgeAnalysis,
)
from amberscope.artifacts.analysis.csvfile import (
    ProteinLigandSaltBridgeCSVFile,
    ProteinLigandWaterBridgeCSVFile,
)
```

### Dihedral analysis

**Before (amberstudio):**
```python
from amberstudio.worknodes.analysis.dihedrals import LigandRotatableBondDihedrals
from amberstudio.artifacts.analysis.csvfile import LigandRotatableBondDihedralsCSVFile
```

**After (amberscope):**
```python
from amberscope.worknodes import LigandRotatableBondDihedrals
from amberscope.artifacts.analysis.csvfile import LigandRotatableBondDihedralsCSVFile
```

### Contact frequency summary and barcode plots

**Before (amberstudio):**
```python
from amberstudio.worknodes.analysis.contactsummary import (
    ContactFrequencySummary,
    ContactBarcodePlot,
)
from amberstudio.artifacts.analysis.csvfile import (
    ContactFrequencySummaryCSVFile,
    ContactFrequencyBlockSummaryCSVFile,
)
from amberstudio.artifacts.analysis.misc import ContactBarcodePlotPNG
```

**After (amberscope):**
```python
from amberscope.worknodes import (
    ContactFrequencySummary,
    ContactBarcodePlot,
)
from amberscope.artifacts.analysis.csvfile import (
    ContactFrequencySummaryCSVFile,
    ContactFrequencyBlockSummaryCSVFile,
)
from amberscope.artifacts.analysis.misc import ContactBarcodePlotPNG
```

### Analysis HTML report

**Before (amberstudio):**
```python
from amberstudio.worknodes.analysis.report import AnalysisHTMLReport
from amberstudio.artifacts.analysis.misc import AnalysisReportHTML, ProLIFLigNetworkHTML
```

**After (amberscope):**
```python
from amberscope.worknodes import AnalysisHTMLReport
from amberscope.artifacts.analysis.misc import AnalysisReportHTML, ProLIFLigNetworkHTML
```

### Watpocket

**Before (amberstudio):**
```python
from amberstudio.worknodes.watpocket import Watpocket
from amberstudio.artifacts.analysis.csvfile import WatpocketCSVFile
from amberstudio.artifacts.analysis.misc import WatpocketDrawPDB
```

**After (amberscope):**
```python
from amberscope.worknodes import Watpocket
from amberscope.artifacts.analysis.csvfile import WatpocketCSVFile
from amberscope.artifacts.analysis.misc import WatpocketDrawPDB
```

**Optional dependency:** Add `amberscope[watpocket]` to your environment.

### Trajectory analysis flows and runners (from ideayacustom)

**Before (ideayacustom):**
```python
from ideayacustom.customflows.trajectoryanalysis import (
    TrajectoryAnalysisFlow,
    ApoProteinRMSDFlow,
    S3TarZekeAnalysisRunner,
    TarApoProteinRMSDRunner,
    S3TarApoProteinRMSDRunner,
)
```

**After (amberscope):**
```python
from amberscope.flows import (
    TrajectoryAnalysisFlow,
    ApoProteinRMSDFlow,
    S3TarZekeAnalysisRunner,
    TarApoProteinRMSDRunner,
    S3TarApoProteinRMSDRunner,
)
```

This move also enabled **ideayacustom to drop its amberscope dependency entirely**, collapsing the coordinated release from three repos (amberstudio, amberscope, ideayacustom) to two.

## What stayed in amberstudio

The following analysis worknodes and artifacts remain in amberstudio. They are imported by amberscope's `AnalysisSpec` factories but live in amberstudio:

**Worknodes:**
- `LigandRMSD`, `ProteinRMSD`, `BindingSiteRMSD`, `BindingSiteRMSF` (rmsd.py)
- `ProteinLigandHBondAnalysis` (hbonds.py)

**Artifacts:**
- All RMSD/RMSF `.dat` and block-summary CSV files
- H-bond CSV and block-summary files

**Why they stayed:** These are core MD-analysis nodes with minimal dependencies. Keeping them in amberstudio avoids a circular dependency (amberstudio needs them for basic workflows; they have no prolif/plotly weight).

**Helper functions in amberstudio** (used by amberscope):
- `write_csv_rows` -- write CSV rows to disk
- `validate_block_config`, `build_block_slices`, `scalar_block_summary_rows` -- block-averaging utilities

Import these from `amberstudio.worknodes.analysis.common`:

```python
from amberstudio.worknodes.analysis.common import write_csv_rows
```

## Breaking changes

### Pickled checkpoints

**Old checkpoints are unloadable.** When you pickle a pipeline containing a moved node (e.g., `ProteinLigandContacts`), the pipeline is pickled by module path:

```
amberscope.worknodes.ProteinLigandContacts  # new path
amberstudio.worknodes.analysis.prolifcontacts.ProteinLigandContacts  # old path
```

When you unpickle an old checkpoint, Python tries to load from the old path, which no longer exists. **No shim is provided** because:
- A shim would require amberstudio to import amberscope, inverting the dependency
- Each project must manage its own compatibility story
- The split was intentional and the old paths are intentionally gone

**Workaround:** Regenerate checkpoints after upgrading.

### amberstudio version requirement

An **old amberstudio that still defines the moved classes** crashes at import time when installed alongside amberscope:

```
WorkNodeRegistryMeta: duplicate class name ProteinLigandContacts
ArtifactRegistry: duplicate (prefix="profilcontacts", suffix=".csv", tags=())
```

Because class names and `(prefix, suffix, tags)` triples are **globally flat and collision-free**, a matched pair is required:
- Old amberstudio + new amberscope = CRASH
- New amberstudio + new amberscope = OK
- Mismatched ideayacustom + new amberscope = amberstudio dependency mismatch

**To upgrade:**

1. Update amberstudio first (to a version that removed the moved classes)
2. Update amberscope immediately after
3. Update ideayacustom when ready (it is now independent)

The exact amberstudio version floor is set when the removal is tagged. See `amberscope/pyproject.toml`:

```toml
# TODO(amberscope#1): replace all of these with one `>=` pin ...
dependencies = ["amberstudio"]
```

The dependency is still unpinned (amberscope#1 tracks the pin). The floor must be the first
amberstudio tag that contains **all** of:

- the removal of the moved analysis classes, and `worknodes/analysis/common.py` plus
  `BaseS3Backup` (ATTMOS/amberstudio#21);
- **#138**: worknodes declare `compute=ResourceRequest(cores=..., gpus=...)`, and the `min_cores`,
  `min_gpus`, `cores` and `gpus` keyword arguments raise `TypeError`. amberscope's
  `ProteinLigandContacts`, `Watpocket` and `AnalysisSpec.contacts_cores` (formerly
  `contacts_min_cores`) are written against this;
- **d618ef05**: a failed node stays `FAILED`, upstream-poisoned nodes end `CANCELLED`,
  `BaseScheduler.launch` ends with `PipelineRunError`, and `scheduler.failed_systems` became
  `scheduler.failures` (a `FailureLedger`). `scopererun` relies on this to tell a partial unit
  from a failed one;
- the upcoming **ResultsH5 attachment hook** (`ResultsH5Attachment`) that amberscope's archive
  payload writes through.

### amberstudio #138 renamed the contacts core knob

`AnalysisSpec.contacts_min_cores` is now `AnalysisSpec.contacts_cores`, and the
`TrajectoryAnalysisFlow`'s `contacts_min_cores` keyword is now `contacts_cores`. The node-level
`min_cores=` keyword is gone: pass `compute=ResourceRequest(cores=n)` (from
`amberstudio.primitives`) to `ProteinLigandContacts` or `Watpocket` instead. `Watpocket` runs its
trajectory mode on `compute.cores` threads.

### amberstudio no longer provides AnalysisHTMLReport

After the migration:
- `AnalysisHTMLReport` lives in amberscope
- amberstudio workflows that need it must `import amberscope`
- Standalone amberstudio runs have no HTML report (they still have RMSD/RMSF/HBonds)

**Before:**
```python
from amberstudio.flows import FlowABFEProduction

flow = FlowABFEProduction(...)  # Included AnalysisHTMLReport by default
pipeline.launch()  # Produces AnalysisReportHTML
```

**After (with analysis):**
```python
import amberscope  # Import to register
from amberstudio.flows import FlowABFEProduction
from amberscope.flows import with_analysis
from amberscope.injection import AnalysisSpec, production_trials

flow = FlowABFEProduction(...)
flow = with_analysis(flow, spec=AnalysisSpec.default())
pipeline.launch()  # Now produces AnalysisReportHTML
```

**After (minimal, no report):**
```python
from amberstudio.flows import FlowABFEProduction

flow = FlowABFEProduction(...)
pipeline.launch()  # Only basic analysis, no report
```

## See also

- **User Guide** > `injection` -- explains the injector and `ScopeStateSlice`
- **User Guide** > `quickstart` -- get started with amberscope
- {doc}`worknodes` and {doc}`artifacts` -- complete reference
