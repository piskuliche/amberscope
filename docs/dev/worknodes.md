# Worknodes reference

This page documents every worknode available in `amberscope`, grouped by category.

## Adapter: state slicing

### ScopeStateSlice

```python
from amberscope.worknodes import ScopeStateSlice

node = ScopeStateSlice(
    wnid="slice_node_id",
    state="first",  # or "last" or a numeric lambda value
)
```

Extracts one lambda window from an alchemical trajectory, making it consumable by standard trajectory-analysis worknodes.

**Input artifacts:**
- `BaseTopologyFile` -- system topology
- `BaseTrajectoryStatesFile` -- lambda-keyed trajectory collection
- `BaseMdoutStates` (optional) -- energy data with provenance (stage, trial, reverse)
- `BaseRestartStatesFile` (optional) -- restart frames per lambda
- `BaseStructureReferenceFile` (optional) -- reference coordinates

**Output artifacts:**
- `BaseTrajectoryFile` -- the sliced trajectory
- `BaseTopologyFile` -- forwarded
- `BaseStructureReferenceFile` -- forwarded (if provided)

All outputs carry provenance stamps: `stage`, `trial`, `reverse`, `lambda_value`.

**Parameters:**
- `state` : `"first"` | `"last"` | numeric lambda value
  - Resolved at run time; `"first"` and `"last"` match against the emitted `LambdaSchedule`.
- `link_trajectory` : `"auto"` (default) | `"always"` | `"never"`
  - How the sliced trajectory is materialized into `work_dir`:
    - `"auto"` -- symlink when the node has no `remote_server`, copy otherwise. Correct by default.
    - `"always"` -- symlink unconditionally, including for remote execution. Only use this when the
      transfer layer dereferences links; amberstudio's rsync helper passes `-L` only for directories
      named `Root`, so a plain remote run would ship a dangling link.
    - `"never"` -- always copy. The pre-existing behaviour and the escape hatch.
  - Topology and structure reference are **always** copied, in every mode.
  - Link targets are written *relative* to the link's own directory, so moving or archiving the
    pipeline tree keeps them valid.

```python
node = ScopeStateSlice(wnid="slice_node_id", state="last", link_trajectory="never")
```

**Hazards of symlinked trajectories (documented, not fixed):**
1. *Checkpoint restore becomes coupled to the source file's lifetime.* amberstudio's checkpoint
   validation uses `Path.exists()`, which follows links, so deleting or archiving the upstream
   lambda-window trajectory invalidates restore for the **whole pipeline**, not only the slice node.
2. *Write-through aliasing.* The link points at the real upstream trajectory. Consumers of
   `ScopeStateSlice` output must treat the trajectory as **read-only**; every current analysis node
   only reads it via `mda.Universe`.

**See also:** `injection` in the **User Guide** for a detailed explanation.

## Aggregation: trial collection

### ScopeTrialCollector

```python
from amberscope.worknodes import ScopeTrialCollector

collector = ScopeTrialCollector(
    wnid="trial_collector",
    provenance={
        "analysis_node_id": {"env": "complex", "trial": 0, "stage": "production", ...},
        ...
    },
)
```

A funnel node that rolls all per-trial analysis outputs into two output CSVs: one long-format summary and one statistics table.

**Inputs:** Multiple artifacts from any number of predecessor nodes, including:
- Time-series `.dat` files (e.g., `LigandRMSDDataFile`)
- `.csv` files with `frame` and `time_ps` columns
- Event tables (contacts, H-bonds, bridges)

**Outputs:**
- `ScopeTrialSummaryCSV` -- long-format rows: `env,trial,stage,lambda,metric,frame,time_ps,value`
- `ScopeTrialStatsCSV` -- per-metric statistics: `env,trial,stage,lambda,metric,n,mean,std,sem,ci_low,ci_high,trial_spread_std,trial_spread_range`

**Parameters:**
- `provenance` : `dict[str, dict]` (optional)
  - Maps node id to trial identity (`env`, `trial`, `stage`, `reverse`, `lambda`). When supplied, trial identity is never re-derived from node ids; the mapping from `inject_analysis()` is authoritative.

**Parsing rules:**
- `.dat` files are treated as `frame time_ps value` series; the artifact `prefix` becomes the metric name.
- `.csv` files are consumed only if they have both `frame` and `time_ps` columns; each numeric column becomes `"<prefix>:<column>"`.
- Event tables (categorical, no numeric columns) contribute a per-frame row count as `"<prefix>:count"`.
- Summary CSVs without `frame`/`time_ps` are skipped and logged.

**See also:** {doc}`artifacts` for the input and output artifact types.

### ScopeTrialReport

```python
from amberscope.worknodes import ScopeTrialReport

reporter = ScopeTrialReport(
    wnid="trial_report",
)
```

A batch node that renders trial data into an interactive plotly HTML dashboard, one trace per metric with trial overlays.

**Inputs:**
- `ScopeTrialSummaryCSV` -- produced by `ScopeTrialCollector`

**Outputs:**
- `ScopeTrialReportHTML` -- self-contained plotly HTML

**Features:**
- Downsamples large trajectories for performance (configurable).
- Groups traces by metric and renders per-system dashboards.
- Sorts systems, metrics, and trace labels for deterministic output.
- One fresh `ScopeTrialReportHTML` instance per system so in-place rebasing never aliases across systems.

## Trajectory analysis: migrated from amberstudio

These five worknodes were moved from amberstudio to reduce its dependency footprint. They are re-exported from `amberscope.worknodes.analysis`.

### ProteinLigandContacts

```python
from amberscope.worknodes import ProteinLigandContacts

node = ProteinLigandContacts(
    wnid="contacts_node",
    ligand_selection="@CA",
    protein_selection=":1-290",
)
```

Computes protein-ligand contact fingerprints using ProLIF.

**Input artifacts:**
- `BaseTopologyFile`
- `BaseTrajectoryFile`

**Output artifacts:**
- `ProLIFContactsCSVFile` -- one row per frame, one column per contact type

**Required dependency:** `prolif` (installed by default with `amberscope`)

### ProteinLigandSaltBridgeAnalysis and ProteinLigandWaterBridgeAnalysis

```python
from amberscope.worknodes import (
    ProteinLigandSaltBridgeAnalysis,
    ProteinLigandWaterBridgeAnalysis,
)

salt_node = ProteinLigandSaltBridgeAnalysis(wnid="salt_bridges")
water_node = ProteinLigandWaterBridgeAnalysis(wnid="water_bridges")
```

Analyze salt and water bridge interactions between protein and ligand. Both nodes measure
minimum-image distances whenever the trajectory carries a periodic box, so a wrapped water or ion is
found next to the solute it touches.

- **Salt bridge:** a charged protein side-chain atom (Arg `NE`/`NH1`/`NH2`, Lys `NZ`, `HIP`
  `ND1`/`NE2`; Asp `OD1`/`OD2`, Glu `OE1`/`OE2`) within 4.0 Å of a ligand atom of the opposite role.
  The ligand's net charge picks the role: at least `+ligand_charge_threshold` (0.5 e) searches the
  ligand's N atoms against the anionic side chains, at most `-ligand_charge_threshold` searches its
  O and S atoms against the cationic ones. A neutral ligand, and a zwitterion, gives an empty table;
  pass `ligand_charge_threshold=None` with selections naming the charged groups to search anyway.
- **Water bridge:** a water oxygen within 3.5 Å of any ligand atom and within 3.5 Å of any protein
  atom in the same frame.

`ProteinLigandContacts` reads the stored coordinates as they are. It logs a warning, counting the
frames, when the ligand and the protein are stored in different periodic images
(`amberscope.worknodes.analysis.bridges.split_image_frames`).

**Input artifacts:** `BaseTopologyFile`, `BaseTrajectoryFile`

**Output artifacts:**
- `ProteinLigandSaltBridgeCSVFile` (salt only)
- `ProteinLigandWaterBridgeCSVFile` (water only)

### LigandRotatableBondDihedrals

```python
from amberscope.worknodes import LigandRotatableBondDihedrals

node = LigandRotatableBondDihedrals(wnid="dihedrals")
```

Extract and analyze rotatable-bond torsion angles from the ligand.

**Input artifacts:** `BaseTopologyFile`, `BaseTrajectoryFile`

**Output artifacts:**
- `LigandRotatableBondDihedralsCSVFile` -- one column per rotatable bond

### ContactFrequencySummary and ContactBarcodePlot

```python
from amberscope.worknodes import (
    ContactFrequencySummary,
    ContactBarcodePlot,
)

summary_node = ContactFrequencySummary(wnid="contact_freq")
barcode_node = ContactBarcodePlot(wnid="contact_barcode")
```

Aggregate contact data over frames and create a heatmap visualization.

**Input artifacts (ContactFrequencySummary):** `ProLIFContactsCSVFile`

**Output artifacts (ContactFrequencySummary):**
- `ContactFrequencySummaryCSVFile`
- `ContactFrequencyBlockSummaryCSVFile`

**Input artifacts (ContactBarcodePlot):** `ProLIFContactsCSVFile`

**Output artifacts (ContactBarcodePlot):** `ContactBarcodePlotPNG`

**Required dependency:** `matplotlib` (installed by default with `amberscope`; used for barcode plots)

### AnalysisHTMLReport

```python
from amberscope.worknodes import AnalysisHTMLReport

node = AnalysisHTMLReport(wnid="analysis_report")
```

Renders an interactive HTML dashboard combining all available analysis outputs.

**Input artifacts (all required):**
- `ProteinLigandHBondCSVFile`
- `ProLIFContactsCSVFile`
- `ContactFrequencySummaryCSVFile`
- `ContactFrequencyBlockSummaryCSVFile`
- `ProteinLigandSaltBridgeCSVFile`
- `ProteinLigandWaterBridgeCSVFile`
- `LigandRotatableBondDihedralsCSVFile`
- `LigandRotatableBondDihedralDiagramsCSVFile`
- Optional: `WatpocketCSVFile` (if watpocket is available)

**Output artifacts:** `AnalysisReportHTML`

**Required dependency:** `plotly` (installed by default with `amberscope`)

**Note:** Because this node requires every analysis artifact as input, it is a *terminal* factory and is only usable with a spec that produces all of them. It is excluded from `AnalysisSpec.default()`.

## Ligand pose RMSD

### ScopeLigandPoseRMSD

```python
from amberscope.worknodes import ScopeLigandPoseRMSD

node = ScopeLigandPoseRMSD(
    wnid="ligand_pose_rmsd",
    ligand_selection="(resname LIG) and not name H*",
    fit_selection="protein and backbone",
)
```

Reports the ligand heavy-atom RMSD after superposing each frame on the protein backbone, so it
measures how far the ligand has moved or turned in the pocket. amberstudio's `LigandRMSD` fits each
frame on the ligand itself and therefore measures only a change of its internal shape: a ligand that
leaves the pocket intact scores near zero there. Defined in
`src/amberscope/worknodes/analysis/poses.py` as a subclass of amberstudio's `BaseMaskedRMSD`.

**Inputs:** `BaseTopologyFile` + `BaseTrajectoryFile`; optional `BaseStructureReferenceFile`.

**Outputs:**
- `ScopeLigandPoseRMSDDataFile` -- `frame time_ps ligand_pose_rmsd_angstrom` series
- `ScopeLigandPoseRMSDBlockSummaryCSVFile` -- only with `block_average=True`

**Parameters:**
- `ligand_selection` : `str`, default `"resname LIG and not name H*"` -- MDAnalysis selection of the reported atoms.
- `fit_selection` : `str`, default `"protein and backbone"` -- MDAnalysis selection each frame is superposed on. Must not include the ligand.
- `reference_frame` : `int`, default `0` -- used unless a `BaseStructureReferenceFile` is supplied.
- Block-averaging knobs, `analysis_label` and `logger` as in `BaseMaskedRMSD`.

**Injection:** the `_ligand_pose_rmsd` factory, part of `AnalysisSpec.rmsd()` and
`AnalysisSpec.default()`. It is `@per_ligand` and `@requires("protein", "ligand")`: it builds
`ligand_selection` as `"(<ligand selection>) and not name H*"`, fits on `protein_rmsd_mask`, and is
gated off the binder, vacuum and target legs.

**Why a separate node, not a second `LigandRMSD`:** `ScopeTrialCollector`, `AnalysisHTMLReport` and
`ScopeS3AnalysisBackup` all key on the artifact class, so two `LigandRMSD` nodes in one chain would
write the same artifact type and could not be told apart downstream.

**Caveat:** the fit uses the stored coordinates, so the ligand and the protein must be in the same
periodic image in every frame; a trajectory where the engine wrapped one away from the other shows a
jump of a box length.

## Pocket hydration: migrated from amberstudio

### Watpocket

```python
from amberscope.worknodes import Watpocket

node = Watpocket(
    wnid="pocket_hydration",
    resnums=["50", "100", "101"],  # Residue numbers to analyze
)
```

Analyzes water penetration into protein pockets using the `watpocket` library.

`watpocket` (checked with 0.1.7) does not apply periodic images: on a wrapped trajectory (`iwrap=1`)
a pocket water stored in another image is not counted, so `water_count` is typically an undercount,
and a protein split across the cell can make it wrong in either direction. Re-image the trajectory
around the protein first when the count matters.

**Input artifacts (one of):**
- Structure mode: `BaseStructureFile` (e.g., PDB)
- Trajectory mode: `BaseTopologyFile` + `BaseTrajectoryFile`

**Output artifacts:**
- `WatpocketCSVFile` -- water penetration statistics
- `WatpocketDrawPDB` -- PDB frames with water positions highlighted
- `PythonScript` -- the analysis script

**Optional dependency:** `watpocket>0.1.6` (activate with `amberscope[watpocket]`)

**Parameters:**
- `resnums` : `list[str]`
  - Residue numbers to analyze (converted to CPPTraj selector format internally).

## Trajectory analysis flows: migrated from ideayacustom

The following flows were moved from `ideayacustom` to `amberscope`. See `flows` in the **User Guide** for details.

- `TrajectoryAnalysisFlow` -- legacy single-trajectory flow with S3/tar runners
- `ApoProteinRMSDFlow` -- RMSD analysis of apoprotein trajectories
- `S3TarZekeAnalysisRunner`, `TarApoProteinRMSDRunner`, `S3TarApoProteinRMSDRunner` -- S3/tar staging and extraction runners

These are re-exported from `amberscope.flows`.

## Replica-exchange analysis

Eleven nodes in `src/amberscope/worknodes/rem.py`, over one Amber `Remlog`. They answer a
question the trajectory analyses cannot: **is the H-REMD ladder actually mixing?** A run can
produce clean RMSD, contact and H-bond analysis while the lambda ladder has a diffusion
bottleneck that quietly invalidates the free energy.

The numerics are in `amberscope.analysis.rem`, vendored from
[REMAnalysis](https://github.com/piskuliche/REMAnalysis); the nodes are I/O and provenance only.

### ScopeREMWalkerTrajectory

The root. Parses the remlog once and replays its accepted swaps.

- **Inputs**: `Remlog` (emitted by `LambdaMDRun` only when `exchange=True`)
- **Outputs**: `ScopeREMWalkerTrajectoryCSV`, `ScopeREMAcceptanceMatrixCSV`

Every other `ScopeREM*` node consumes *these*, not the log. Otherwise nine nodes would each
decompress the same `.tar.zst`, and the replay — the one intermediate a human might want to
inspect — would exist only inside each node's memory. Same shape as
`ProteinLigandContacts → ContactFrequencySummary`.

### The eight analyses

All take `ScopeREMWalkerTrajectoryCSV`; the one marked † also takes `ScopeREMAcceptanceMatrixCSV`,
which arrives from the same single predecessor — two artifact types, one parent, so the
one-predecessor invariant holds.

| Node | Output | Reports |
|---|---|---|
| `ScopeREMWalkerDiffusion` | `ScopeREMDiffusionCSV` | squared displacement from each walker's start |
| `ScopeREMOccupancy` | `ScopeREMOccupancyCSV` | occupancy profile per starting window |
| `ScopeREMExchangeAcceptance` † | `ScopeREMExchangeAcceptanceCSV` | `P(accept \| walker, window)` and its attempt counts |
| `ScopeREMExchangeFlux` | `ScopeREMExchangeFluxCSV` | per-window rate constants, per-boundary flux |
| `ScopeREMReplicaFlow` | `ScopeREMReplicaFlowCSV` | Trebst–Troyer `f(lambda)` and suggested window density (blank where `f` does not fall) |
| `ScopeREMRoundTrips` | `ScopeREMRoundTripCSV`, `ScopeREMTraversalTimeCSV` | one-way traversals and round trips (two traversals by one walker) per starting window; pooled traversal durations |
| `ScopeREMConvergence` | `ScopeREMConvergenceCSV` | replica flow per block, as a stationarity check |
| `ScopeREMWalkerDrift` | `ScopeREMWalkerDriftCSV` | per-`(walker, window)` net drift `k_up - k_down` |

† also takes `ScopeREMAcceptanceMatrixCSV`. (`ScopeREMSummary`, below, takes it too.)

`ScopeREMRoundTrips` emits two artifacts rather than one because they are indexed differently —
per window and per traversal — so merging them would mean padding one with blanks.

Nodes that report a rate take `exchange_interval` (default `1.0`, i.e. per exchange attempt).
The physical interval is derivable from the mdin `numexchg`/`nstlim`, which `LambdaMDRun` knows
but does not stamp on the `Remlog`, so it is a parameter rather than something a node can
discover. `ScopeREMConvergence` also takes `n_blocks` (default 2, minimum 2).

### ScopeREMSummary and ScopeREMReport

`ScopeREMSummary` takes both replay outputs and writes `ScopeREMSummaryJSON` — the headline
metrics. `NaN` becomes `null`: `json.dumps` would otherwise emit the bare token `NaN`, which is
not JSON and which a strict reader rejects.

`ScopeREMReport` fans in over the nine analysis CSVs and writes `ScopeREMReportHTML`. Like
`AnalysisHTMLReport` it sets `need_all_input_artifacts=False` so each card degrades on its own,
and like it `_run` still raises when *nothing* usable arrives — relaxing the input gate must not
make the node vacuous.

**It is a separate node rather than extra cards on `AnalysisHTMLReport`.** That report is built
per `(target, window)`; a remlog describes one whole `LambdaMDRun`. Feeding one REM node into
every window's report would give it N successors and print the same diagnostic on N pages.

### The invariant: REM outputs never reach ScopeTrialCollector

**Their axis is the exchange attempt, not the MD frame.** `ScopeTrialCollector` builds a frame
axis from frame-dense MD sources and left-merges counts onto it; doing that to an
exchange-indexed count yields a number that means nothing.

Enforced two ways, both tested in `tests/worknodes/test_rem.py`: no REM class is a declared
collector input, so `filter_input_artifacts` drops them before `_run` is entered; and every REM
table is `row_scope="reduction"` with no `frame`/`time_ps` column, so nothing could pick one up
even if the input gate changed. Do not "fix" the apparent gap by adding them.

## Rehydration: re-running analysis on an S3 backup

When re-running analysis on an S3Backup prefix (via `ScopeRerunSource` and `ScopeRerunFlow`), two
additional REM-specific invariants apply:

### Compressed remlogs must be decompressed

S3Backup writes remlog archives as `.tar.zst` single-file wrappers (one per trial+leg). The REM nodes
expect a decompressed `Remlog` (suffix `.log`). `_check_file` compares `filepath.suffix == ".zst"`,
so a `.log.tar.zst` file fails validation. The staging layer (`rerun/stage.py`) must decompress
such archives into the `__trials__/` tree before `ScopeRerunSource` emits them.

### RBFE edge systems with `~` separator now pass validation

The rerun planner pins `sysname` to the original backup group's sysname, which for RBFE/CBFE edge
runs is `src~dst`. The `rem._SAFE_SYSNAME` pattern (`[A-Za-z0-9._-]+`) was strict enough to reject
this. It now accepts `~` (safe in POSIX paths and S3 keys), allowing edge reruns to pass through
all eleven REM nodes. This also makes the REM analysis usable on live RBFE runs that declare
`AnalysisSpec.rem()` — if such runs were failing with `ValueError` before, this fixes that too.

## Staging constraints for custom staging pipelines

If you are adding a new rehydration path (ingesting from S3, local storage, or another source):

### K1: Pipeline.root flattens everything into one work_dir

`Pipeline.root` is a `WorkNodeDummy(link_output_files=True)` that symlinks every starting artifact
— and every member of every `BaseStatesFile` — flat into ONE `work_dir`. Same-basename files collide
regardless of staging subdirectory. **Never stage multiple files with the same basename into different
system directories; the second one silently overwrites the first at `Pipeline.root`.**

The solution: create a subdirectory hierarchy (`__trials__/<trial>_<leg>/` in the rerun case) that
never becomes a system, so it never reaches `Pipeline.root`. Only the `__seed__/` directory (the one
system) feeds `root`.

### K2: scan_system_dirs naming restrictions

System directory names are validated by `scan_system_dirs`. It raises `InvalidPipeline` on:
- Names containing `_` (underscore)
- Names starting with `__` or `allow_` or containing `rbfe` or `.`
- Mixing Vertex and Edge systems in one pipeline

The allowed set is: alphanumerics, `-`, `.` (but not leading). **Use the original system name from
the backup if it passed once; if you are synthesizing one, keep it simple.** The edge separator
is `~` (now accepted by REM nodes), so `src~dst` is valid for RBFE/CBFE edges.

## Worknode implementation guide

### New worknodes

To add a new worknode to amberscope:

1. Subclass `BaseSingleWorkNode`, `BaseFunnelWorkNode`, or `BaseBatchWorkNode`
2. Decorate with `@worknodehelper`
3. Name it `Scope*` (e.g., `ScopeMyAnalysis`)
4. Implement all four template methods: `__init__`, `_run`, `_try_and_skip`, `fill_output_artifacts`
   - `WorkNodeRegistryMeta` validates signatures at import time and rejects incomplete implementations
5. Define input/output artifact types
6. Export from `worknodes/__init__.py`
7. Add tests

### Registry collision

The class-name namespace is global and flat across `amberstudio` + `amberscope` + `ideayacustom`. A duplicate class name or artifact `(prefix, suffix, tags)` triple causes an import-time crash, not a warning. Use `Scope*` prefixes for new classes to avoid collisions.

See also: {doc}`development`.
