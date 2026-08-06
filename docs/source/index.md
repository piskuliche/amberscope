# amberscope documentation

`amberscope` provides trajectory-analysis worknodes, artifacts, and flows built on top of [amberstudio](https://github.com/ATTMOS/amberstudio). It enables structural analysis of Amber MD and alchemical free-energy trajectories: protein-ligand contacts, salt and water bridges, ligand torsion analysis, per-trial aggregation, and interactive HTML dashboards.

The package has a **strictly one-way dependency** on amberstudio: `amberscope` imports `amberstudio`, never the other way around. Registration of worknodes and artifacts happens as an import-time metaclass side effect with no entry points or plugin system.

## What lives here

`amberscope` owns five trajectory-analysis worknodes and their artifact classes, migrated from amberstudio to reduce amberstudio's dependency footprint:

- `ProteinLigandContacts` (ProLIF fingerprints)
- `ProteinLigandSaltBridgeAnalysis` and `ProteinLigandWaterBridgeAnalysis` (structural interactions)
- `LigandRotatableBondDihedrals` (torsion analysis)
- `ContactFrequencySummary` and `ContactBarcodePlot` (aggregate contact analysis)
- `AnalysisHTMLReport` (interactive dashboard)

It also adds capabilities amberstudio does not have:

- `ScopeStateSlice` -- the adapter that makes trajectory analysis of alchemical runs possible
- `inject_analysis()` -- a DAG injector that bolts analysis subgraphs onto existing flows or pipelines
- `ScopeTrialCollector` and `ScopeTrialReport` -- per-trial aggregation into trial-indexed CSVs and an HTML report

## Install

Clone the repository:

```bash
git clone git@github.com:ATTMOS/amberscope.git
cd amberscope
```

Create and activate a virtual environment:

```bash
uv venv .venv && source .venv/bin/activate
```

Install in editable mode. A plain install is fully usable: `prolif`, `plotly`, `matplotlib` and
`pandas` are required dependencies, so every flow and worknode works out of the box.

```bash
pip install -e .
```

Extras are only needed for optional features and tooling: `watpocket`, `docs`, `dev`, or `all`.
The `analysis` extra still resolves but is **deprecated and empty** -- its packages are now
required dependencies.

```bash
pip install -e ".[all]"
```

Build the documentation:

```bash
sphinx-build -b html docs/source/ docs/build/html/
```

Open the docs locally in a browser:

```
<PATH>/amberscope/docs/build/html/index.html
```

## Quick example

The shortest path to value is to build a flow, inject analysis, and inspect the result:

```python
import amberscope
from amberstudio.flows import FlowABFEProduction
from amberscope.injection import AnalysisSpec, inject_analysis, production_trials

flow = FlowABFEProduction(name="abfe", heating_restraint_mask=":1-10",
                          end_trial_complex=4, end_trial_binder=2)
result = inject_analysis(
    flow,
    AnalysisSpec.rmsd(),
    select=production_trials,
    states=("first", "last"),
)
print(len(result.created_nodes), result.provenance)
```

See {doc}`quickstart` for a complete walkthrough.

```{toctree}
:caption: Contents
:maxdepth: 1

quickstart
injection
worknodes
artifacts
load_and_plot
flows
migration
development
```

```{toctree}
:caption: Reference
:maxdepth: 1

```
