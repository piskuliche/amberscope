# Inject analysis into a CBFE edge

**Goal:** attach analysis to a complex-based free-energy edge, which is the one *mixed*-topology
case amberscope handles — three legs, two environments, and a different ligand in each binder box.

Read {doc}`inject-abfe` and {doc}`inject-rbfe` first.

## Three legs, two environments

{py:class}`~amberstudio.flows.FlowCBFEProduction` builds three legs:

| Leg | Environment | Holds |
|---|---|---|
| `complex` | `complex` | **both** ligands, dual topology, in the receptor |
| `binder_src` | `binder` | ligand 1 only (`resname L01`), in water |
| `binder_dst` | `binder` | ligand 2 only (`resname L02`), in water |

Those are two independent axes, and conflating them is the mistake this page exists to prevent:

- **Environment** answers *what can I compute here*. `binder_src` and `binder_dst` are both a
  ligand in water, so they gate identically — `env_for_leg` collapses both to `"binder"`, and
  capability gating cannot tell them apart because there is nothing to tell apart.
- **Leg** answers *on what*. `binder_src` and `binder_dst` hold **different** ligands, so they must
  not be *analysed* identically. `ligands_for_leg` is the per-leg counterpart that says which
  ligand each one holds, matched positionally out of the dual-topology pair.

## Inject

```python
from amberstudio.flows import FlowCBFEProduction
from amberscope.injection import AnalysisSpec, inject_cbfe_analysis

flow = FlowCBFEProduction(name="cbfe", heating_restraint_mask=":1-10")

result = inject_cbfe_analysis(flow, AnalysisSpec.default() | AnalysisSpec.report())
```

Or fluently, which builds the identical graph:

```python
from amberscope.flows import with_cbfe_analysis

flow = with_cbfe_analysis(
    FlowCBFEProduction(name="cbfe", heating_restraint_mask=":1-10"),
    spec=AnalysisSpec.default() | AnalysisSpec.report(),
)
```

`inject_cbfe_analysis` wraps the selector so that each target is stamped with the ligands its own
leg actually holds. Omit `spec` and it defaults to `AnalysisSpec.default() | AnalysisSpec.report()`;
omit `ligands` and it uses the standard `resname L01` / `resname L02` pair.

```
Targets:         8      (4 complex + 2 binder_src + 2 binder_dst)
Slices:          16     (8 targets × 2 windows)
Analysis nodes:  128
Total new nodes: 146
```

## What each leg got

| Leg | Analysis nodes | Which |
|---|---|---|
| `complex` | 120 | every factory, once per ligand where ligand-scoped |
| `binder_src` | 4 | `scope_ligand_rmsd`, **`_lig1` only** |
| `binder_dst` | 4 | `scope_ligand_rmsd`, **`_lig2` only** |

```
scope_ligand_rmsd_t1_binder_src_cbfe_first_lig1
scope_ligand_rmsd_t1_binder_src_cbfe_last_lig1
scope_ligand_rmsd_t2_binder_src_cbfe_first_lig1
scope_ligand_rmsd_t2_binder_src_cbfe_last_lig1

scope_ligand_rmsd_t1_binder_dst_cbfe_first_lig2
scope_ligand_rmsd_t1_binder_dst_cbfe_last_lig2
...
```

Both axes are visible in those ids at once: `_lig1` on `binder_src` and `_lig2` on `binder_dst` is
the **leg** axis; the absence of every protein-requiring factory on both is the **environment**
axis. Neither disturbs the other.

## Why one call, not three

It is tempting to call `inject_analysis` once per leg. Don't — and the reason is structural rather
than stylistic.

`scope_trial_collect`, `scope_trial_report` and `scope_s3_analysis` are **fixed ids** for a given
`wnid_prefix`; `collector_parents` is built per call; and the DAG is never scanned for existing
analysis nodes. So:

- **Repeat the prefix** and every call silently merges onto the *first* collector, whose provenance
  then covers one leg's worth of trials.
- **Vary the prefix** and you get three reporters whose `scope-trial-report.html` collide at
  `leaf`, plus three collectors and three uploaders.

Per-target ligands keep the whole edge to **one** collector, **one** reporter and **one** uploader.

```{note}
Consequence, deliberate and worth knowing: a **live** CBFE run publishes one `scope_trial_collect`
spanning all three legs, whereas a `scopererun` re-analysis of the same edge publishes three — one
per ligand-coherent partition sub-prefix. Per-analysis node ids still agree, because they embed the
production trial id. ABFE and RBFE are unaffected: neither has a single-ligand leg.
```

## The negative control

`with_analysis(flow, spec, ligands=dual_topology_ligands())` is the call an operator would naturally
reach for, and **nothing refuses it**:

```python
from amberscope.flows import with_analysis
from amberscope.injection.inject import dual_topology_ligands

flow = with_analysis(FlowCBFEProduction(name="cbfe", heating_restraint_mask=":1-10"),
                     AnalysisSpec.ligand_rmsd(),
                     ligands=dual_topology_ligands())
```

It applies one flat ligand list to every leg, so it really does build a
`scope_ligand_rmsd_t1_binder_src_cbfe_..._lig2` node — a `resname L02` analysis on a `binder_src`
box that contains only `L01`. That node matches zero atoms and fails at run time, hours later, and
because analysis nodes carry `fails_system=False` it then disappears from the outputs without
taking the run down.

This is the failure `inject_cbfe_analysis` exists to prevent. Use it, or `with_cbfe_analysis`, for
any CBFE flow.

## The structural ceiling behind all this

The injector cannot do per-leg ligand mapping on its own: `env_for_leg` collapses
`binder_src`/`binder_dst` into `binder`, which is exactly the distinction CBFE needs, and
`inject_analysis` takes one flat, call-wide ligand list. `cbfe_leg_scoped` resolves that by wrapping
the *selector* to stamp each `TargetNode` with its own `ligands`, which the injector then honours
per target. The flow layer enforces what the injector cannot express.

The same distinction shows up again in reruns: a `ScopeRerunFlow` refuses two ligands aimed at a
single-ligand leg, and `S3BackupAnalysisRunner` answers that refusal by partitioning the sweep into
ligand-coherent runs. See {doc}`after-the-fact`.

## Next

- {doc}`rem-diagnostics` — replica-exchange diagnostics, which ignore legs entirely
- {doc}`after-the-fact` — re-analysing a CBFE edge from its backup, including the partitioning
- {doc}`../injection` — "Three legs: mixed-topology CBFE"
- amberstudio's [CBFE tutorial](https://rutgerslbsr.gitlab.io/amberstudio/user/tutorial_cbfe.html)

---

*Every snippet and number on this page, including the negative control, is pinned by
`tests/docs/test_tutorial_cbfe.py`.*
