# Extension Points

amberscope has four places you plug custom behaviour in: analysis worknodes, analysis artifacts,
the schema registry that describes their output, and the injection spec that wires them into a
workflow. Unlike amberstudio, most of amberscope's contracts are enforced by the **test suite**
rather than at import time — a worknode with no `SCHEMAS` entry imports fine, runs fine, and then
fails `pytest`. Several steps below are therefore easy to skip and produce no error until CI runs.

This page is the ordered recipe. The normative rules it summarises live in
`amberscope_codebase-docs/analysis-output-contract.md` (the ten output-contract rules) and
`amberscope_codebase-docs/development.md` (ten hard rules, each an import-time crash or a silent
runtime failure); this page tells you what to *do*, those tell you what must remain *true*.

## New analysis worknode

The complete recipe, in dependency order. `ProteinLigandSaltBridgeAnalysis`
(`src/amberscope/worknodes/analysis/bridges.py`) is the simplest complete example — one input pair,
one CSV, one manifest — and is worth reading alongside this.

Steps 2, 5, 6 and 8 are the ones that fail the suite silently if skipped.

### 1. Define the artifact class first

Artifacts must exist before worknodes: `src/amberscope/__init__.py:1-6` states that artifacts are
imported first *because* `@worknodehelper` declarations reference artifact classes.

Add to `src/amberscope/artifacts/analysis/csvfile.py` (or `misc.py`, or a new module):

```python
@fileartifact
class ScopeMyAnalysisCSVFile(BaseCSVFile):
    """A class for my-analysis CSV artifacts."""

    prefix: str = "scope-my-analysis"
    suffix: str = ".csv"
    tags: tuple[str, ...] = ("scope", "my-analysis")

    def __init__(self, filepath: filepath_t, *args, **kwargs) -> None:
        super().__init__(filepath, *args, prefix=self.prefix, suffix=self.suffix, **kwargs)
```

Three naming rules, all enforced by `tests/test_registry.py`: the class name starts with `Scope`,
the `prefix` starts with `scope-`, and `tags` contains `"scope"`. These apply to *new* amberscope
classes only — classes that moved here from amberstudio keep their original identity, because
renaming them would break `ArtifactRegistry.create_instance_by_filename` and every existing
`artifactmap.yaml`.

`@fileartifact` (`amberstudio/src/amberstudio/artifacts/artifactsdecorators.py:31-91`) raises unless
the class subclasses a `Base*` artifact, declares `prefix`/`suffix`/`tags`, and takes `filepath` as
its first parameter after `self` with every later parameter defaulted.

### 2. Append the class name to the registry test's literal list

`tests/test_registry.py:168-175` asserts **exact equality** against a hardcoded list:

```python
def test_amberscope_defines_the_expected_new_artifacts() -> None:
    new_names = sorted(name for name in _amberscope_classes(ArtifactRegistry.name) if name.startswith("Scope"))
    assert new_names == [
        "ScopeAnalysisManifestJSON",
        ...
    ]
```

A correctly named new class still fails the suite until you add it here. There is an identical list
for worknodes at `tests/test_registry.py:158-165` — see step 8.

Do **not** add a new class to `MOVED_ARTIFACTS` / `MOVED_WORKNODES` (`tests/test_registry.py:22-52`)
to silence the naming check. Those sets exempt classes that genuinely came out of amberstudio.

### 3. Export it

`src/amberscope/artifacts/analysis/__init__.py` — star-import the module **and** add the class name
to `__all__`. That `__all__` is load-bearing twice over: it drives the `SCHEMAS` coverage test
(step 5) and the S3 allowlist test (step 6).

### 4. Write the worknode class

Pick a base class:

| Base | Use when |
|---|---|
| `BaseSingleWorkNode` | One system, one upstream node. **The default for analysis** — every analysis node in amberscope uses it. |
| `BaseFunnelWorkNode` | Fan-in over several predecessors for one system. `ScopeTrialCollector` uses it. |
| `BaseBatchWorkNode` | Needs every system at once. `ScopeTrialReport` uses it. |

```python
@worknodehelper(
    file_exists=True,
    input_artifact_types=(BaseTopologyFile, BaseTrajectoryFile),
    output_artifact_types=(ScopeMyAnalysisCSVFile,),
)
class ScopeMyAnalysis(BaseSingleWorkNode):
    ...
```

`@worknodehelper` is a decorator **factory** — always call it with parentheses. Its parameters:
`file_exists` checks every matched input file exists; `input_artifact_types` is matched by
`isinstance` and also builds the base-class keys you index with
(`self.input_artifacts["BaseTopologyFile"]`); `need_all_input_artifacts=False` when inputs are
conditional; `optional_artifact_types` for inputs that are used if present; `enforce_output_types`
gates the post-`_run` check.

```{warning}
Write `(Foo,)`, not `(Foo)`. `bridges.py:39` and `contactsummary.py:204` both write a bare class in
parentheses — it happens to work because `isinstance` accepts a class, but it is not a tuple.
```

`WorkNodeRegistryMeta` requires four methods — `__init__`, `_run`, `_try_and_skip`,
`fill_output_artifacts` — and validates their signatures against `TemplateWorkNode` **at import
time** (`amberstudio/src/amberstudio/worknodes/baseworknode.py:110-130`). A missing method is a
`WorkNodeError` the moment the module is imported. Raising `NotImplementedError` from the body is
acceptable; the method must merely exist with a compatible signature.

`_run` must take `cwd`, and `sysname` too for a `BaseSingleWorkNode` — the decorator raises
`TypeError` at decoration time otherwise
(`amberstudio/src/amberstudio/worknodes/worknodesdecorators.py:791-819`). New parameters must be
keyword-only or defaulted.

Validate every constructor parameter in `__init__`, log via `self.node_logger.error(err_msg)`, then
raise with that same message. If your node needs an optional dependency, guard the import at module
scope and raise `ImportError` from `__init__` — never defer that check to `_run`.

For the canonical skeleton, run `printworknode`, which ships with amberstudio and prints the
`TemplateWorkNode` source that the metaclass validates against.

### 5. Add the `SCHEMAS` entry

`src/amberscope/analysis/schema.py`. Not optional: every artifact exported from
`amberscope.artifacts.analysis.__all__` must have one, or
`tests/analysis/test_contract.py::test_every_exported_analysis_artifact_has_a_schema` fails. An
artifact with no entry also falls through to the collector's every-numeric-column auto-discovery,
which is the bug that motivated the contract in the first place.

```python
    ScopeMyAnalysisCSVFile: AnalysisSchema(
        row_scope=ROW_SCOPE_EVENT,
        metrics=(replace(_COUNT, label="My events"),),
        columns=_FRAME_AXIS
        + (
            Column("distance_angstrom", unit="angstrom", label="Distance", role=ROLE_DETAIL),
            Column("protein_resid", unit="", label="Protein residue", role=ROLE_IDENTIFIER),
        ),
    ),
```

Declare `row_scope` (`frame`/`event`/`reduction`/`opaque`), `dialect`, `columns` and `metrics`.
Reuse the shared blocks — `_FRAME_AXIS`, `_COUNT`, `_BLOCK_SUMMARY_KEYS`, `_CONTACT_KEYS` — and the
`_dat_series()` / `_block_summary()` factories rather than repeating their columns.

The rule most often got wrong: **a magnitude is `ROLE_DETAIL`, not `ROLE_METRIC`.** A count is
defined on every frame, so a frame with no event contributes `0`. A distance is *undefined* on such
a frame — averaging it answers "mean distance given that an event exists", a different quantity
from what the column name suggests. Only counts may be trial metrics from an event table.

Seven parametrized contract tests pick up your entry automatically and will fail it for: an unknown
dialect or role; a `frame`/`event` scope missing `frame` and `time_ps` as `ROLE_AXIS`; a unit outside
`UNIT_VOCABULARY`; a `_angstrom`/`_deg`/`_ps`/`_count` suffix disagreeing with the declared unit; a
metric naming a column that is not declared or not `ROLE_METRIC`; and an opaque schema carrying
metrics or missing a `content_type`.

```{note}
Insertion position matters and fails silently. `schema_for` walks `SCHEMAS` in insertion order and
returns the first `issubclass` hit, so a base declared before its subclass would shadow it. Put the
most specific entries first; `test_no_schema_key_shadows_another` catches the mistake.
```

### 6. Add a `PLOTTERS` entry, if the schema declares metrics

`src/amberscope/analysis/plot.py`. Required if and only if your `SCHEMAS` entry has a non-empty
`metrics` tuple — `tests/analysis/test_plot.py::test_every_schema_that_declares_metrics_has_a_plotter`
enforces it, because declaring a metric and providing no plotter means the quantity is collected but
can never be drawn, and nothing else notices. Forbidden for opaque artifacts.

For a new event table, reuse the shared plotter:

```python
    ScopeMyAnalysisCSVFile: _bind(_event_table_plot, artifact=ScopeMyAnalysisCSVFile),
```

Adding a `PLOTTERS` entry also obliges you to add a fixture writer to `_write_all` in
`tests/analysis/test_plot.py` — `test_for_artifact_covers_every_plotter` is an exact-equality check
against that fixture set.

### 7. Write the manifest in `fill_output_artifacts`

```python
    def fill_output_artifacts(self, sysname: str, *, out_csv: Path) -> ArtifactContainer:
        if not out_csv.exists():
            err_msg = f"Expected ScopeMyAnalysis output not found: {out_csv}"
            self.node_logger.error(err_msg)
            raise FileNotFoundError(err_msg)
        artifacts: list[Any] = [ScopeMyAnalysisCSVFile(out_csv)]
        container = ArtifactContainer(sysname, artifacts)
        write_manifest(self.work_dir, container, sysname=sysname, node_id=self.id)
        return container
```

You write no manifest code. `write_manifest` derives everything from the container plus `SCHEMAS`,
so adding the schema entry in step 5 is the only action needed to make your artifact fully described
in every manifest. Because the manifest is derived it is regenerated on every call — including the
`_try_and_skip` call, which is what keeps a completed node skippable.

See the gotcha below before wiring it anywhere else.

### 8. Export the worknode, and append it to the registry test

`src/amberscope/worknodes/analysis/__init__.py` — star-import and `__all__`. A node placed under
`worknodes/analysis/` propagates to `worknodes/__init__.py` automatically; a node placed directly
under `worknodes/` needs an explicit entry in that file's literal `__all__` tuple.

Then append the class name to the literal list at `tests/test_registry.py:158-165`, exactly as in
step 2.

### 9. Wire it into `inject_analysis`, if it should run by default

See [Wiring into inject_analysis](#wiring-into-inject-analysis) below.

### 10. Validate

```bash
ruff check src tests
mypy src tests
pytest
ruff format src tests
```

`mypy.ini` does not set `ignore_errors`, so the tree must type-check clean.

## Gotcha: the manifest is written, but is never an output artifact

**`ScopeAnalysisManifestJSON` must not appear in `output_artifact_types`, and must not be in the
returned `ArtifactContainer`.** It appears in zero `@worknodehelper` declarations and zero
`ArtifactContainer` constructions across `src/`, and that is deliberate.

Making a per-node sidecar an output artifact is the obvious design, and it breaks every fan-in
consumer. `AnalysisHTMLReport` fans in over every analysis node of a system, and
`BaseScheduler.get_output_from_ancestors`
(`amberstudio/src/amberstudio/schedulers/schedulers.py:139-190`) refuses to merge two ancestors that
emit the same artifact type unless the consumer sets `takes_multiple_artifacts` /
`takes_multiple_nodes`. Every analysis node emits a manifest, so declaring it an output made every
injected report unschedulable — the run died before the report started:

```
RuntimeError: Node scope_report_t1_complex_abfeproduction_first has ancestors which
output the same artifacts. Common artifacts: ['ScopeAnalysisManifestJSON[default]'].
```

The scheduler already exempts `RunConfigFile` from that guard for exactly this reason — a sidecar
every node emits is not a real conflict — but the exemption is a hardcoded amberstudio class name,
and teaching the platform about an amberscope class would be the wrong direction for a downstream
package.

Nothing consumes the manifest in Python, so staying off the graph costs nothing:
`amberscope.analysis.load.discover` reads it from the filesystem, and
`ScopeS3AnalysisBackup._sibling_manifests` (`src/amberscope/worknodes/s3analysis.py:241-274`) globs
`scope-manifest_*.json` beside every collected artifact so uploads still include it.

The regression test is
`tests/analysis/test_manifest.py::test_sibling_analysis_nodes_do_not_collide_at_a_fan_in_consumer`,
which asserts the scheduler guard's own condition across two real sibling nodes. Its docstring
records why it exists in that form: the per-node manifest tests all passed while the pipeline was
unschedulable, so the fan-in condition needed its own test.

The `node_id` in `scope-manifest_{sysname}_{node_id}.json` is load-bearing for a second, unrelated
reason: every analysis node's outputs travel to `flow.leaf`, a `WorkNodeDummy` that copies every
input artifact into one directory, so a bare `scope-manifest_{sysname}.json` would have the system's
nodes silently overwrite each other.

## Gotcha: the registry namespaces are global and flat

Class names and `(prefix, suffix, tags)` triples are unique across **amberstudio + amberscope +
ideayacustom combined**. A collision is an import-time exception for anyone with all three
installed, not a test failure:

```python
# amberstudio/src/amberstudio/artifacts/baseartifact.py:313-315
if cls_name in meta_cls.name:
    raise ArtifactError(f"Artifact {cls_name} already registered")
```

with the same check on the `(prefix, suffix, tags)` triple at `baseartifact.py:370-384`, and the
symmetric pair for worknodes at `baseworknode.py:69-88`. Classes named `Base*` are skipped, which is
why amberscope can subclass `BaseCSVFile` across the package boundary. A concrete artifact may never
subclass another concrete artifact (`baseartifact.py:292-300`).

`WatpocketDrawPDB` (`src/amberscope/artifacts/analysis/misc.py:57-64`) is the deliberate exception:
it is **not** `@fileartifact`-decorated, because its `(prefix, suffix)` is resolved explicitly by the
`Watpocket` worknode rather than by filename lookup. Undecorating makes a class invisible to
`ArtifactRegistry` and therefore to the naming tests — but it is still in `__all__`, so it is *not*
invisible to the `SCHEMAS` coverage test or the S3 allowlist test. Undecorating is not a way to skip
steps 5 and 6.

## New analysis artifact

Covered by steps 1–3 and 5–6 above. An artifact added without a worknode still needs its `SCHEMAS`
entry, its `__all__` export, and its line in the registry test's literal list.

If the artifact should be consumed by an existing node, add it to that node's
`input_artifact_types` — `AnalysisHTMLReport` (`src/amberscope/worknodes/analysis/report.py`) or
`ScopeTrialCollector`'s `_CSV_TYPES` / `_TIME_SERIES_DAT_TYPES`
(`src/amberscope/worknodes/trialcollect.py:131-154`, whose comment explains which artifacts are
deliberately excluded and why).

## S3 upload

New artifacts must be added to `SCOPE_ANALYSIS_ARTIFACT_TYPES` in
`src/amberscope/worknodes/s3analysis.py`. The test pins it by set equality in both directions
against `amberscope.artifacts.analysis.__all__`, so you cannot add to one without the other.

The allowlist alone is not sufficient to keep trajectories out of the upload:
`S3Backup._extract_paths` walks `filepath`, `parent_filepath`, `states` and `filepaths`
recursively, so a `.nc` nested inside an allowed artifact's `states` mapping would be uploaded
anyway. `DEFAULT_EXCLUDE_SUFFIXES` is the hard guard. If your artifact can hold nested paths, check
both.

(wiring-into-inject-analysis)=
## Wiring into `inject_analysis`

`src/amberscope/injection/spec.py`. A factory takes `(spec, wnid, target)` and returns a node:

```python
@requires("protein", "ligand")
def _my_analysis(spec: "AnalysisSpec", wnid: str, target: TargetNode) -> BaseWorkNode:
    del target
    from amberscope.worknodes.analysis.myanalysis import ScopeMyAnalysis

    return ScopeMyAnalysis(wnid, ligand_selection=spec.ligand_selection, logger=spec.logger)
```

The import is function-scope on purpose: it keeps `AnalysisSpec` importable even when an optional
dependency is missing.

Which tuple it goes in:

| Tuple | For nodes that |
|---|---|
| `factories` | read the **trajectory** |
| `derived_factories` | read **another node's output** — must carry `@derives_from(parent)` |
| `terminal_factories` | fan in over everything else |

`@requires(...)` gates the factory on environment capabilities (`"protein"`, `"ligand"`, `"water"`).
Both markers set an attribute **on the factory object itself and create no wrapper**, because
`AnalysisSpec.__or__` de-duplicates factories by identity and module-level factories pickle by
reference — a wrapper would break both spec composition and pipeline checkpointing. Give a derived
factory the same capabilities as its parent so both are gated out of an incompatible environment
together.

`AnalysisSpec.__post_init__` raises at spec-construction time if a `derived_factories` entry is
unmarked or names a parent absent from `factories`, rather than silently building nothing at
injection time.

**Never set `fails_system` yourself.** The injector assigns it (`inject.py:474-478`), defaulting to
`False`: analysis is a diagnostic side branch, and a failing analysis node must never abort the
free-energy run it is observing.

### Gotcha: two levels is the ceiling

From the `AnalysisSpec` docstring:

> **Two levels is the intended ceiling, not a step toward N.** `factories` and `derived_factories`
> cover "reads the trajectory" and "reads another node's output", which is every analysis shape
> amberscope has. A third level should not be added as a third tuple: collapse to a single
> `factories` tuple whose entries each carry an optional `derives_from`, and have the injector build
> the nodes in topological order of that marker.

Also note the one-chain invariant: an injected analysis node must have **exactly one** predecessor.
Two `ScopeStateSlice` nodes feeding one analysis node both emit the same trajectory artifact type
and trip the same `get_output_from_ancestors` guard described above.

### Attachment is a marker, not a tier

The ceiling above is about *derivation depth* — how many nodes deep a chain runs. **Attachment
level is a separate axis**, and it is expressed as a marker on the factory rather than as another
tuple, which is exactly what the note above recommends doing instead of adding tiers.

```python
from amberscope.injection import attaches_to_target

@attaches_to_target
def _my_factory(spec, wnid, target):
    ...
```

Use it when your node's input is something the **target itself** emits that `ScopeStateSlice` does
not forward. The replica-exchange family is the motivating case: it reads `Remlog`, and the slice
carries only topology, trajectory and structure reference.

Three consequences, all of which the injector handles for you:

- The node is wired after the target node, not after a slice. The single-predecessor invariant still
  holds — what changes is *which* node the predecessor is.
- It is built **once per target**, outside the window loop. A remlog is per run, so building one per
  window would run identical work `len(states)` times.
- If a target's only kept factories are target-attached, **no `ScopeStateSlice` is created** for it.
  An orphan slice would sit in the graph as a leaf, copying a trajectory for nothing.

**A derived factory inherits its parent's attachment.** Mark only the head of a chain; its children
follow. `__post_init__` rejects a child marked `@attaches_to_target` whose parent is not — a child
hanging off a slice while its parent hangs off the target would be unschedulable.

Like `@requires` and `@derives_from`, the marker is set on the **unwrapped** function: `__or__`
de-duplicates by identity, and module-level factories pickle by reference for checkpointing.

Target-attached nodes reach the terminal fan-in and `ScopeS3AnalysisBackup`, but **not**
`ScopeTrialCollector` — the same exclusion, for the same reason, as the derived contact-frequency
tables. See the collector-exclusion invariant in {doc}`worknodes`.

## See also

- {doc}`development` — the validation sequence, code style, and testing gates.
- {doc}`load_and_plot` — the public API for reading and plotting what your worknode writes.
- {doc}`artifacts` — every artifact class with its prefix, suffix and tags.
- `amberscope_codebase-docs/analysis-output-contract.md` — the normative ten rules.
- `amberscope_codebase-docs/development.md` — ten hard rules, each an import-time crash or a silent
  runtime failure.
