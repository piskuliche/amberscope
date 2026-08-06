# Reading and plotting analysis outputs

`amberscope.analysis` is the public API for reading and plotting what the analysis worknodes
write. You do not need a running pipeline, a scheduler, or even amberstudio's artifact
machinery — a directory of output files is enough.

It has two layers you will use directly:

- **`load`** returns tidy `pandas` frames. It knows every dialect amberscope writes, so your code
  does not have to.
- **`plot`** returns `plotly` figures — never HTML. If you want your own styling, stop at the
  figure.

Both read from `amberscope.analysis.schema.SCHEMAS`, the single declaration of what each output
contains. The rules producers follow are specified in
`amberscope_codebase-docs/analysis-output-contract.md`, which lives in the wrapper amberform
repository rather than in this one; {doc}`extension-points` summarises the parts you need when
adding an analysis worknode.

## The problem this solves

Analysis outputs are not all encoded the same way, and cannot be:

| Producer | On disk | Rows |
|---|---|---|
| RMSD (amberstudio) | whitespace `.dat`, `#`-commented | one per frame |
| watpocket | CSV | one per frame |
| H-bonds, salt/water bridges | CSV | one per **event** — frames with none have no row |
| ProLIF contacts | CSV with a 4-level `MultiIndex` header | wide boolean matrix |
| LigNetwork, barcode, reports | HTML / PNG / PDB | not tabular at all |

Reading these used to mean knowing which producer wrote which file. `load` removes that.

## Getting a timeseries

`read_series` is the canonical reader. It **always** returns the same four columns with the same
dtypes, whatever the source:

```python
from amberscope.analysis import load

series = load.read_series("run/sysA/rmsd_node/ligand-rmsd_sysA.dat")
list(series.columns)      # ['frame', 'time_ps', 'metric', 'value']
series.attrs["unit"]      # 'angstrom'
series.attrs["label"]     # 'Ligand RMSD'
```

The same call on a frame-dense CSV or on a sparse event table gives an identically shaped frame.
That is the point: downstream code stops branching on the producer.

### Counts densify, magnitudes do not

The one behaviour worth understanding before you trust an average.

An event table only has rows for frames where something happened. A frame with **zero** H-bonds
produces no row. So `read_series` on an event table zero-fills against the frame axis:

```python
from amberscope.analysis import frames, load

axis = frames.frame_index("run/sysA/rmsd_node/ligand-rmsd_sysA.dat")

counts = load.read_series("run/sysA/hbond_node/protein-ligand-hbonds_sysA.csv", index=axis)
list(counts["value"])     # [1.0, 2.0, 0.0, 1.0, 0.0, 3.0]   <- frames 2 and 4 had none
```

Magnitudes are **not** zero-filled, because they are undefined on such a frame — a frame with no
H-bond does not have an H-bond distance of zero. Use `read_detail`, and expect `NaN`:

```python
detail = load.read_detail(
    "run/sysA/hbond_node/protein-ligand-hbonds_sysA.csv",
    "distance_angstrom",
    index=axis,
)
list(detail["distance_angstrom"])   # [2.8, 2.85, nan, 2.8, nan, 2.9]
```

Averaging a magnitude with the gaps filled in answers "mean H-bond distance *given that an H-bond
exists*", which is not the quantity the column name suggests. That is why magnitudes are never
collected as trial metrics.

Pass `index=` whenever you have a frame-dense source. Without it, `read_series` infers the axis
from the file's own rows and logs a warning — trailing frames in which nothing happened cannot be
recovered that way.

## Discovering what is in a directory

```python
for ref in load.discover("run/sysA/hbond_node"):
    print(ref.artifact_type.__name__, ref.schema.dialect, ref.schema.row_scope)
# ProteinLigandHBondCSVFile csv event
```

Each `OutputRef` carries `path`, `artifact_type` and `schema` (the schema holds `dialect`,
`row_scope`, `columns`, `metrics`). `discover` uses the `scope-manifest_*.json` written beside
the outputs when present, and falls back to filename resolution when not.

To get every metric in a directory keyed by metric name:

```python
by_metric = load.read_directory("run/sysA")
sorted(by_metric)   # ['ligand-rmsd', 'protein-ligand-hbonds:count', 'watpocket:water_count']
```

`read_directory` builds one shared frame axis across the directory, so sparse tables densify
against the real trajectory rather than against themselves.

## Reading a file as it is

When you want the raw table rather than a series — including the non-timeseries ones:

```python
table = load.read_table("run/sysA/contacts_node/prolif-contacts.csv")   # wide MultiIndex, parsed
table.attrs["units"]     # {'time_ps': 'ps', 'distance_angstrom': 'angstrom', ...}
```

`read_table` never raises for a missing, empty, or unreadable file — it returns `None`. Opaque
artifacts (PNG, HTML, PDB) also return `None`, by design: the contract describes them, it does
not pretend they are tables.

## Plotting

Every primitive takes a frame and returns a `plotly.graph_objects.Figure`. Axis titles and units
come from the schema, so they stay correct without you passing them.

```python
from amberscope.analysis import load, plot

fig = plot.timeseries(load.read_series(".../ligand-rmsd_sysA.dat"))
fig.show()
```

The primitives:

```python
plot.timeseries(series, *, title=None, overlay=None)
plot.distribution(frame, column, *, bins=None, range=None, density=False, title=None)
plot.joint_distribution(frame, x, y, *, bins=40, title=None)
plot.bars(frame, *, x, y, error=None, orientation="h", title=None)
plot.heatmap(frame, *, index, columns, values, title=None, colorscale="Blues", zmin=None, zmax=None)
plot.errorbars(blocks, *, x, y, ci=("ci_low", "ci_high"), overlay=None, title=None)
plot.barcode(contacts, *, top_n=None)
```

`overlay=` names a column whose distinct values become one trace each — that is how the report
draws three RMSD selections on a shared axis.

### Plotting by artifact, without choosing a primitive

`for_artifact` picks the right primitive from the artifact class:

```python
fig = plot.for_artifact("run/sysA/rmsd_node/ligand-rmsd_sysA.dat")

figs = plot.for_artifact("run/sysA/hbond_node/protein-ligand-hbonds_sysA.csv")
# a list: the densified count series, then the distance-vs-angle density
```

It returns a `Figure`, a `list[Figure]`, or `None` for an opaque artifact or one with no
plotter. Event tables and the per-torsion dihedral panels return lists, so handle both.

```python
figures = plot.for_directory("run/sysA/hbond_node")   # {key: Figure}
```

### Rendering to HTML

`figure_html` is the only thing that produces HTML. `PlotlyBundle` hands the plotly.js bundle to
whichever figure renders first and `False` to the rest, so a multi-figure page carries the
library exactly once:

```python
bundle = plot.PlotlyBundle(plot.BUNDLE_INLINE)   # or plot.BUNDLE_CDN
html = "".join(plot.figure_html(fig, bundle) for fig in figures.values())
```

Use `BUNDLE_INLINE` for a self-contained file that works offline, `BUNDLE_CDN` to keep it small.
`AnalysisHTMLReport` uses CDN; `ScopeTrialReport` uses inline.

## Reading outputs without Python

Each worknode directory carries `scope-manifest_{sysname}_{node_id}.json` describing every file
it wrote — artifact class, dialect, row scope, columns with units and roles, and which columns
are trial metrics. It is generated from `SCHEMAS`, so it cannot drift from what the readers
believe.

```json
{"amberscope_manifest": 1, "sysname": "sysA", "worknode": "scope_hbonds_t1",
 "files": [{"path": "protein-ligand-hbonds_sysA.csv", "dialect": "csv", "row_scope": "event",
            "columns": [{"name": "distance_angstrom", "unit": "angstrom", "role": "detail"}],
            "metrics": [{"name": "protein-ligand-hbonds:count", "unit": "count"}]}]}
```

Paths are relative to the manifest's own directory, so a copied or downloaded directory stays
self-describing.

## See also

- {doc}`artifacts` — every artifact class with its prefix, suffix and tags.
- {doc}`worknodes` — the nodes that produce these files.
