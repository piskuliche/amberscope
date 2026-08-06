# Development workflow

amberscope development follows the same validation sequence as amberstudio. This page covers the local checks before sending up a change, integration testing, and how the code contracts for worknodes and artifacts are enforced.

## Validation sequence

Run these four checks before sending up a change, in this order:

```bash
ruff check src tests
mypy src tests
pytest
ruff format src tests
```

`ruff check` lints; `mypy` runs type-checking against the project's `mypy.ini` settings; `pytest` runs the test suite; `ruff format` normalizes formatting last so it doesn't fight with lint fixes made along the way.

### Type checking

amberscope's `mypy.ini` (`mypy.ini`) does **not** set `ignore_errors` — the codebase is expected to type-check clean. Some `# type: ignore` comments exist where mypy's inference is overly strict (e.g., `src/amberscope/worknodes/analysis/bridges.py:80` and `bridges.py:244`); these are load-bearing and should not be removed without verification.

## Integration tests

Integration tests are skipped by default. Enable them with:

```bash
TEST_AMBERSCOPE_INTEGRATION=1 pytest
```

Integration tests read amberstudio's `tests/data/integration/` fixtures from the sibling worktree. If the sibling is absent, tests skip with a clear message. Override the path with:

```bash
TEST_AMBERSCOPE_AMBERSTUDIO_DATA=/path/to/amberstudio/tests/data \
  TEST_AMBERSCOPE_INTEGRATION=1 pytest
```

**Note:** amberscope ships no benchmark data of its own. It is a downstream consumer only.

## Extending amberscope

To add a new analysis worknode, artifact, or schema entry, see {doc}`extension-points`. The recipe walks ten ordered steps, several of which are enforced only by the test suite — a worknode with no `SCHEMAS` entry imports and runs fine, then fails `pytest`. The test files are the contract.

Related concept pages: {doc}`worknodes`, {doc}`artifacts`, {doc}`load_and_plot`.

## Naming rules

### New worknodes and artifacts

Always prefix new classes with `Scope*` and new artifact files with `scope-*`:

- **Worknode class:** `ScopeMyAnalysis`
- **Artifact class:** `ScopeMyResultCSV`
- **Artifact prefix:** `scope-my-result`
- **Artifact tags:** include `"scope"`

This prevents collisions with amberstudio and ideayacustom in the global registry.

### Moved worknodes and artifacts

Keep their original names, prefixes, and tags. Never rename a class you moved from amberstudio — the `(prefix, suffix, tags)` triple is used by `ArtifactRegistry.create_instance_by_filename` and existing `artifactmap.yaml` files depend on it.

Example: `ProteinLigandContacts` keeps the prefix `profilcontacts`, never becoming `ScopeProteinLigandContacts`.

## Registry uniqueness

Class names and `(prefix, suffix, tags)` triples are global and flat across amberstudio + amberscope + ideayacustom. A collision is an import-time crash, not a warning. Keep tests passing by appending new class names to the literal lists in `tests/test_registry.py` — {doc}`extension-points` step 2 and step 8 explain why.

## Dependency guards

`prolif`, `plotly`, `matplotlib`, and `pandas` are required runtime dependencies. `watpocket` is the only optional extra. When a worknode depends on a package that might be missing:

1. Guard the module-scope import with a sentinel flag
2. Validate in `__init__`, not in `_run`, and raise `ImportError` with a clear fix
3. Never defer optional-dependency checks to runtime

See {doc}`extension-points` section *Wiring into `inject_analysis`* for how to keep `AnalysisSpec` importable when an optional dependency is absent.

## See also

- {doc}`extension-points` — the ordered recipe for adding worknodes and artifacts
- {doc}`worknodes` — reference for all worknode classes
- {doc}`artifacts` — reference for all artifact classes
- {doc}`load_and_plot` — the public API for reading and plotting worknode output
- {doc}`migration` — the history of which classes came from amberstudio
- `tests/test_registry.py` — source-of-truth literal lists of class names
- `tests/conftest.py` — environment variable gates
