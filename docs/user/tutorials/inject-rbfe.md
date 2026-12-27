# Inject analysis into a dual-topology RBFE edge

**Goal:** attach analysis to a relative-binding-free-energy edge, where **two** transforming
ligands share one simulation box, so every ligand-scoped analysis has to run twice.

Read {doc}`inject-abfe` first — this page assumes its vocabulary.

## The dual-topology situation, in one paragraph

{py:class}`~amberstudio.flows.FlowRBFEOptProduction` is dual topology: both endpoint ligands are
present in the same trajectory at once, one being decoupled while the other is coupled. amberstudio
places them at the **Amber masks** `:1` and `:2`. But every amberscope analysis node selects
through **MDAnalysis**, and there the two ligands are `resname L01` and `resname L02` — the
resnames amberstudio's `BaseEdgeBuilder` actually writes into the edge topology. One analysis run
over the box as a whole would pool the two ligands into one meaningless series, so each
ligand-scoped factory is built once per ligand, and the ligand's label rides in its outputs.

## Inject

```python
from amberstudio.flows import FlowRBFEOptProduction
from amberscope.injection import inject_dual_topology_analysis

flow = FlowRBFEOptProduction(
    name="rbfeopt",
    end_trial_complex=1,
    end_trial_binder=1,
    heating_restraint_mask=":1-10",
)

result = inject_dual_topology_analysis(flow, states=("last",))
```

That is the whole call. `inject_dual_topology_analysis` is the two-ligand front for
`inject_analysis`: it builds the ligand pair with `dual_topology_ligands()` and forwards everything
else. Its defaults are `resname L01` / `resname L02`, labelled `lig1` / `lig2`.

```
Targets:         2
Slices:          2
Analysis nodes:  19
Total new nodes: 23
```

## What got built, and why it is 19

```
scope_binding_site_rmsd_t1_complex_rbfeopt_last_lig1
scope_binding_site_rmsd_t1_complex_rbfeopt_last_lig2
scope_contact_barcode_t1_complex_rbfeopt_last_lig1
scope_contact_barcode_t1_complex_rbfeopt_last_lig2
scope_contact_frequency_t1_complex_rbfeopt_last_lig1
scope_contact_frequency_t1_complex_rbfeopt_last_lig2
scope_contacts_t1_complex_rbfeopt_last_lig1
scope_contacts_t1_complex_rbfeopt_last_lig2
scope_hbonds_t1_complex_rbfeopt_last_lig1
scope_hbonds_t1_complex_rbfeopt_last_lig2
scope_ligand_pose_rmsd_t1_complex_rbfeopt_last_lig1
scope_ligand_pose_rmsd_t1_complex_rbfeopt_last_lig2
scope_ligand_rmsd_t1_binder_rbfeopt_last_lig1
scope_ligand_rmsd_t1_binder_rbfeopt_last_lig2
scope_ligand_rmsd_t1_complex_rbfeopt_last_lig1
scope_ligand_rmsd_t1_complex_rbfeopt_last_lig2
scope_protein_rmsd_t1_complex_rbfeopt_last          <- the only unlabeled node
scope_report_t1_complex_rbfeopt_last_lig1
scope_report_t1_complex_rbfeopt_last_lig2
```

Everything ligand-scoped appears twice, with a `_lig1` / `_lig2` suffix. `scope_protein_rmsd` does
not: **the protein has no ligand in it**, so building it twice would produce two identical series
under two names. Factories are marked `@per_ligand` individually, and only the marked ones
duplicate.

Both ligands' chains hang off the **same** `ScopeStateSlice` — 2 slices for 2 targets × 1 window,
not 4. The slice, the ligand-free factories, the collector and the reporter are all shared. This is
why one injection call is both cheaper and more correct than two calls with different
`wnid_prefix`es: two calls would duplicate the slice, duplicate `protein_rmsd` into two *unlabeled*
nodes that re-create exactly the metric pooling the labels exist to prevent, and give you two
reporters whose `scope-trial-report.html` collide at `leaf`.

Note there is **one report per ligand**, not one per window. `AnalysisHTMLReport` sets neither
`takes_multiple_artifacts` nor `takes_multiple_nodes`, so a single report fanning in over both
ligands' chains would receive two artifacts of each ligand-scoped class and the scheduler would
raise before `_run` was ever entered.

## Where the ligand label lives

The label rides in the **metric name** (`{prefix}@{label}[:{metric}]`), never in the trial key. Two
consequences, both deliberate:

- Both ligands stay on one frame axis in `ScopeTrialSummaryCSV` — they are, after all, the same
  frames.
- `ScopeTrialStatsCSV` stops pooling them with no special-casing, because `metric` is already part
  of its grouping key.

The label is also part of every node id, and every uploading node id is an S3 key component. So
changing a label changes every key: an S3-key comparison between a live run and a rerun is against
a *per-ligand* injection, never an unlabeled one.

```{warning}
**MDAnalysis selections are not Amber masks.**

`FlowRBFEOptProduction` places its ligands at the Amber masks `:1` and `:2`, and it is very natural
to pass those straight through. Don't. These work nodes select through MDAnalysis, where `":1"`,
`"resid 1"` and `":1-10"` are either invalid or match the wrong atoms.

The failure is the worst kind: **it happens at run time, not at injection time**. The DAG builds
cleanly, the pipeline launches, and hours later a node dies with
`ValueError: Ligand selection matched 0 atoms`. Since analysis nodes carry `fails_system=False`,
the run continues and the node simply vanishes from the outputs.

Use `resname L01` / `resname L02`, which is what `dual_topology_ligands()` gives you, and what the
`scopererun --dual-topology` flag resolves to — so a live run and a rerun of its backup produce
matching node ids and matching S3 keys.
```

## Custom ligands

If your topology names them differently — or you want different labels in the output filenames —
pass selections and labels explicitly:

```python
result = inject_dual_topology_analysis(
    flow,
    ligand1="resname MOL",
    ligand2="resname LIG",
    labels=("src", "dst"),
    states=("last",),
)
```

For finer control, build `LigandTarget` objects yourself and hand them to
`inject_analysis(..., ligands=(...))`. A `LigandTarget` takes a `label`, a `selection`, and an
optional `binding_site_selection` that defaults to `"(byres (protein and around 5 (<selection>))) and not name H*"`:

```python
from amberscope.injection import AnalysisSpec, LigandTarget, inject_analysis

ligands = (
    LigandTarget(label="lig1", selection="resname L01"),
    LigandTarget(label="lig2", selection="resname L02", binding_site_selection="protein and around 8 (resname L02)"),
)
result = inject_analysis(flow, AnalysisSpec.default(), states=("last",), ligands=ligands)
```

Labels are validated at construction with amberstudio's `validate_analysis_label`, so they are
filename-safe and cannot contain the label separator. Duplicate labels are refused.

`ligands=()` — the default for plain `inject_analysis` — reproduces the single-ligand graph node
for node and id for id.

## Next

- {doc}`inject-cbfe` — the mixed-topology case, where one leg holds both ligands and two hold one
  each
- {doc}`../injection` — cost arithmetic for the per-ligand case
- amberstudio's [RBFE tutorial](https://rutgerslbsr.gitlab.io/amberstudio/user/tutorial_rbfe.html)

---

*Every snippet, node id and number on this page is pinned by
`tests/docs/test_tutorial_rbfe.py`.*
