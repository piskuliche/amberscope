# Environment and Installation

This page is for whoever is setting up an amberscope host: creating the Python environment, installing the package and its optional extras, and understanding which dependencies are required versus optional. It does not cover running an analysis (see the **User Guide**) or the internal package layout (see the **Dev Guide**).

## Python environment

amberscope targets Python 3.10, 3.11, or 3.12 (`requires-python = ">=3.10"`). Any standard Python environment manager works — `venv`, `conda`, or `mamba` — though the parent package amberstudio requires the external Amber toolchain, which is normally installed through conda/mamba. A conda/mamba environment is therefore the common choice in practice:

```bash
mamba create -n amberscope python=3.11
mamba activate amberscope
```

## Build backend

amberscope uses hatchling and hatch-vcs as its build backend (line 2 of `pyproject.toml`). The version is derived from git tags, so a git clone with full history is the natural development setup.

## Installing the package

Install amberscope from the GitHub repository (source or development):

```bash
git clone https://github.com/ATTMOS/amberscope.git
cd amberscope
pip install -e ".[dev]"
```

Or for a non-development install:

```bash
pip install .
```

## Releasing to PyPI

`.github/workflows/publish-pypi.yml` publishes a release when a bare version tag (`0.2.0`,
`0.2.0rc1`) reaches the `piskuliche/amberscope` mirror, which `mirror-to-remotes.yml` pushes it to
when the tag is pushed to ATTMOS/amberscope. The job runs only in the mirror, and the tagged commit
must be on `main`. The job builds the
source archive and the wheel, checks that their names match the tag and that the wheel holds the
package, and uploads them through PyPI trusted publishing from the `pypi` GitHub environment; no
token is stored. The source archive carries `src/amberscope`, `pyproject.toml`, `README.rst` and
`LICENSE.txt` only. The same tag also runs the GitLab registry job and the docs release.

Two things are set up once, outside this repository: a trusted publisher for the `amberscope`
project on PyPI that names the mirror, the workflow file and the `pypi` environment; and the `pypi`
environment in the mirror. That environment accepts deployments from version tags only. It has no
required reviewer (the mirror's plan does not offer one for a private repository), so a version tag
that reaches the mirror publishes without a further approval step. A version cannot be uploaded to
PyPI twice.

amberscope is also available in the GitLab mirror (`gitlab.com/RutgersLBSR/amberscope`) for anyone who prefers to install from there, though the GitHub repository is the primary source.

## Required runtime dependencies

amberscope declares three required runtime dependencies that cannot be optional: `prolif`, `plotly`, and `matplotlib` (line 32 of `pyproject.toml`). The reason is stated in the project file itself: `AnalysisSpec.default()` builds contact and report nodes, so these cannot be optional without making the default install unusable. `pandas` is also required, imported at module scope by the analysis worknodes; it previously survived only transitively via MDAnalysis but is now explicit.

`amberstudio` is a one-way required dependency: amberscope depends on amberstudio, but there is no circular dependency.

MDAnalysis is imported throughout amberscope but arrives transitively via amberstudio — a real fragility worth stating, since a future amberstudio version might optionalize it. Do not rely on MDAnalysis being present unless you have verified that amberstudio has installed it.

## Optional extras

`pyproject.toml` declares optional dependency groups (`pip install amberscope[<extra>]`, combinable as e.g. `amberscope[aws,docs]`):

| Extra      | Installs                                          | For |
|------------|---------------------------------------------------|-----|
| `watpocket` | `watpocket>0.1.6`                                | Water and ion counting (optional analysis enhancement). |
| `aws`      | `amberstudio[aws]` (which installs `boto3`)       | The S3 analysis uploader (see **S3 Analysis Upload**). |
| `docs`     | Sphinx, MyST, and the related theme/extension packages | Building the three documentation guides. |
| `dev`      | `scipy-stubs`, `ruff`, `pytest`, `pytest-xdist`, `mypy` | Contributor tooling: linting, type-stub coverage, and parallel test execution. |
| `analysis` | *(empty)*                                         | Deprecated alias for backward compatibility. `prolif`, `plotly`, and `matplotlib` are now required runtime dependencies, so this extra was reduced to an empty placeholder to keep existing `amberscope[analysis]` installs resolving. It will be removed in a future release. |

`amberscope[all]` pulls in `watpocket`, `aws`, `docs`, `dev`, and `analysis` together.

### The `aws` extra and boto3

`boto3` is optional and imported under a guarded `try/except ImportError` inside `src/amberscope/worknodes/s3analysis.py`, so the package itself always imports without the `aws` extra — only constructing a real `ScopeS3AnalysisBackup` uploader requires it. See **S3 Analysis Upload** for details.

### `pytest-xdist` and parallel testing

`pytest-xdist` is declared in the `dev` extra and is not automatically installed if you install amberscope in isolation (e.g., `pip install amberscope[docs]`). For parallel test runs (`pytest -n <workers>`), install the `dev` extra explicitly.

## Test-suite environment gates

The test suite uses several environment variables to gate optional-dependency tests and integration suites:

- `TEST_AMBERSCOPE_INTEGRATION=1` — runs integration tests (live under `tests/integration/`; skipped by default).
- `TEST_AMBERSCOPE_AMBERSTUDIO_DATA` — overrides the location of amberstudio's integration fixture data. amberscope owns no benchmark data of its own; its integration tests read amberstudio's fixtures from the sibling worktree at `../amberstudio/tests/data/integration/lambda_t1_complex_abfeproduction/complex/` by default. Set this variable to point to an alternate location, or the tests skip with an explicit reason when the sibling checkout is absent.

See `tests/conftest.py` and `amberscope_codebase-docs/testing.md` for the complete gating logic.
