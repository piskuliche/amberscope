# Development guide

This page covers testing, type checking, code standards, and extending amberscope with new worknodes and artifacts.

## Validation

Run the full validation suite from the repository root:

```bash
ruff check src tests
mypy src tests
pytest
ruff format src tests
```

### Type checking

Unlike amberstudio and ideayacustom, amberscope's `mypy.ini` does **not** set `ignore_errors = True`. The codebase is expected to type-check clean:

```bash
mypy src tests
```

No `# type: ignore` comments should appear in the repository.

### Code style

Code is formatted with `ruff`:

```bash
ruff format src tests
```

Linting checks import order, unused imports, and other style issues:

```bash
ruff check src tests
```

### Testing

Run tests with pytest, optionally in parallel:

```bash
pytest
pytest -n 4  # parallel with xdist
```

**Integration tests** are skipped by default. Enable them with:

```bash
TEST_AMBERSCOPE_INTEGRATION=1 pytest
```

Integration tests read amberstudio's `tests/data/integration/` fixtures from the sibling worktree. If the sibling is absent, tests are skipped. Override the path with:

```bash
TEST_AMBERSCOPE_AMBERSTUDIO_DATA=/path/to/amberstudio/tests/data/integration \
  TEST_AMBERSCOPE_INTEGRATION=1 pytest
```

**Note:** amberscope ships no benchmark data of its own. It is a downstream consumer only.

## Adding a new worknode

To add a new trajectory-analysis worknode:

### 1. Define the class

Subclass the appropriate base class and decorate with `@worknodehelper`:

```python
# src/amberscope/worknodes/myanalysis.py

from amberstudio.worknodes import BaseSingleWorkNode, worknodehelper
from amberstudio.artifacts import BaseTopologyFile, BaseTrajectoryFile, ArtifactContainer

@worknodehelper
class ScopeMyAnalysis(BaseSingleWorkNode):
    """Your analysis description."""
    
    input_artifact_types = (BaseTopologyFile, BaseTrajectoryFile)
    optional_artifact_types = ()
    
    def __init__(
        self,
        wnid: str,
        param1: str = "default",
        logger=None,
    ) -> None:
        super().__init__(wnid, logger=logger)
        self.param1 = param1
    
    def _run(
        self,
        topology: BaseTopologyFile,
        trajectory: BaseTrajectoryFile,
        work_dir: dirpath_t,
    ) -> ArtifactContainer:
        """Run the analysis."""
        # Do work here
        output_path = Path(work_dir) / "result.csv"
        # ... compute and write ...
        return ArtifactContainer([
            ScopeMyResultCSV(output_path)
        ])
    
    def _try_and_skip(
        self,
        topology: BaseTopologyFile,
        trajectory: BaseTrajectoryFile,
    ) -> bool:
        """Return True if this work node can be skipped."""
        return False
    
    def fill_output_artifacts(
        self,
        topology: BaseTopologyFile,
        trajectory: BaseTrajectoryFile,
    ) -> tuple[str, ...]:
        """Return the artifact ids that will be in the container."""
        return ("ScopeMyResultCSV",)
```

### 2. Define output artifacts

Artifacts go in `src/amberscope/artifacts/analysis/`:

```python
# src/amberscope/artifacts/analysis/myanalysis.py

from amberstudio.artifacts.artifactsdecorators import fileartifact
from amberstudio.artifacts.analysis.csvfile import BaseCSVFile
from amberstudio.primitives import filepath_t

@fileartifact
class ScopeMyResultCSV(BaseCSVFile):
    """Result of my analysis."""
    
    prefix: str = "scope-my-result"
    suffix: str = ".csv"
    tags: tuple[str, ...] = ("scope", "my", "result")
    
    def __init__(self, filepath: filepath_t, *args, **kwargs) -> None:
        super().__init__(filepath, *args, prefix=self.prefix, suffix=self.suffix, **kwargs)
```

### 3. Export from __init__.py

Add to `src/amberscope/worknodes/__init__.py`:

```python
from .myanalysis import ScopeMyAnalysis

__all__ = (...) + ("ScopeMyAnalysis",)
```

Add to `src/amberscope/artifacts/analysis/__init__.py`:

```python
from .myanalysis import ScopeMyResultCSV

__all__ = (...) + ("ScopeMyResultCSV",)
```

### 4. Write tests

Create `tests/worknodes/test_myanalysis.py`:

```python
import pytest
from pathlib import Path
from amberscope.worknodes import ScopeMyAnalysis
from amberscope.artifacts.analysis import ScopeMyResultCSV

def test_myanalysis_runs(tmp_path):
    """Test the analysis works."""
    node = ScopeMyAnalysis("test_node", param1="value")
    
    # Set up inputs (use fixtures or real data)
    topology = ...
    trajectory = ...
    
    # Run
    result = node._run(topology, trajectory, tmp_path)
    
    # Verify output exists and is valid
    assert len(result.artifacts) == 1
    assert isinstance(result.artifacts[0], ScopeMyResultCSV)
    assert result.artifacts[0].filepath.exists()
```

### 5. Add to AnalysisSpec (optional)

If you want your node available as a factory in `AnalysisSpec`:

```python
# src/amberscope/injection/spec.py

def _my_analysis(
    spec: "AnalysisSpec",
    wnid: str,
    target: TargetNode,
) -> BaseWorkNode:
    del target
    return ScopeMyAnalysis(
        wnid,
        param1=spec.param1,  # Use shared params if available
        logger=spec.logger,
    )

# Then add a classmethod to AnalysisSpec:

@classmethod
def my_analysis(cls) -> "AnalysisSpec":
    """Preset spec for my analysis."""
    return cls(factories=[_my_analysis])
```

## Naming rules

### New worknodes and artifacts

Prefix with `Scope*` and use `scope-*` prefix in artifacts:

- **Worknode:** `ScopeMyAnalysis`
- **Artifact:** `ScopeMyResultCSV` with prefix `scope-my-result` and tags including `"scope"`

This avoids collisions with amberstudio and ideayacustom in the global namespace.

### Moved worknodes and artifacts

Keep their original names and prefixes. Do **not** rename them, even for consistency. The `(prefix, suffix, tags)` triple is used by `ArtifactRegistry.create_instance_by_filename` and existing `artifactmap.yaml` files.

Example: `ProteinLigandContacts` remains `ProteinLigandContacts` with prefix `profilcontacts`, never renamed to `ScopeProteinLigandContacts`.

## Registry and namespace

The class-name and `(prefix, suffix, tags)` namespaces are **global and flat** across amberstudio + amberscope + ideayacustom. Collisions are detected at import time by:

- `WorkNodeRegistryMeta` -- checks class names
- `ArtifactRegistry` -- checks `(prefix, suffix, tags)` triples

A collision causes an import-time crash, not a warning.

**Safe practices:**
1. Always use `Scope*` for new classes
2. Always check the registry before choosing a name
3. Never rename moved classes
4. Keep tests of registry hygiene passing (see `tests/test_registry.py`)

## Worknode template methods

Every `BaseSingleWorkNode` subclass must implement four template methods. `WorkNodeRegistryMeta` validates their signatures at import time:

```python
class MyWorkNode(BaseSingleWorkNode):
    def __init__(self, wnid: str, **kwargs) -> None:
        super().__init__(wnid, **kwargs)
    
    def _run(
        self,
        <input artifacts>,
        work_dir: dirpath_t,
    ) -> ArtifactContainer:
        """Do the work and return output artifacts."""
    
    def _try_and_skip(
        self,
        <input artifacts>,
    ) -> bool:
        """Return True if work can be skipped (output already exists)."""
    
    def fill_output_artifacts(
        self,
        <input artifacts>,
    ) -> tuple[str, ...]:
        """Return the class names of artifacts that _run() will emit."""
```

All four must be present; the meta class rejects incomplete implementations at import time.

## Dependency guards

`prolif`, `plotly`, `matplotlib` and `pandas` are **required** runtime dependencies -- the analysis
worknodes are the package, so a default `pip install amberscope` must be fully usable. `watpocket`
is the only genuinely optional extra. The `analysis` extra is retained as an empty, deprecated alias
so existing `amberscope[analysis]` installs keep resolving.

The import guards below are still required for both cases: they keep the failure mode clear and
early for anyone force-installing without dependencies (`--no-deps`), and they are the mechanism for
truly optional extras like `watpocket`.

When a worknode depends on a package that may be absent (e.g., `prolif`, `plotly`, `watpocket`):

1. **Guard the module-scope import** with a sentinel:

```python
try:
    import prolif
    _HAS_PROLIF = True
except ImportError:
    _HAS_PROLIF = False
```

2. **Validate in `__init__`**, not in `_run`:

```python
def __init__(self, wnid: str, ...) -> None:
    super().__init__(wnid, ...)
    if not _HAS_PROLIF:
        raise ImportError(
            "prolif is required by amberscope but is not importable. "
            "Cannot use this worknode. Reinstall with: pip install amberscope"
        )
```

3. **Name the remedy.** The message must say how to fix it. For a required dependency that is
   `pip install amberscope`; for a genuinely optional one it is the extra, e.g.
   `pip install 'amberscope[watpocket]'`.

4. **Never silence the error.** Fail fast with a clear message at construction time, before the pipeline runs.

## Architecture: dependency direction

The dependency direction is **strictly one-way:**

```
amberscope -> amberstudio
ideayacustom -> amberscope, amberstudio
```

Never:
- Import amberscope in amberstudio
- Import ideayacustom in amberscope or amberstudio

This is enforced by:
- Manual code review
- CI checks (see `.gitlab-ci.yml`)
- Static analysis (grep for "amberscope" in amberstudio source)

## See also

- {doc}`injection` -- how `AnalysisSpec` factories work
- {doc}`worknodes` -- reference for all worknodes
- {doc}`artifacts` -- artifact registration and naming
- `pyproject.toml` -- test configuration and dependencies
- `tests/` -- test suite structure
