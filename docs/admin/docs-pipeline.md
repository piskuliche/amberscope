# Documentation Pipeline

This page documents amberscope's documentation build-and-publish pipeline for whoever has to maintain or debug it. It does not address end users reading the guides.

## The three guides

Documentation is split into three audience-scoped Sphinx projects, each with its own `conf.py` and its own directory under `docs/`:

| Guide   | Source directory | Audience                              | Builds          |
|---------|------------------|---------------------------------------|-----------------|
| `user`  | `docs/user/`     | People running amberscope             | Lightweight (no autodoc) |
| `admin` | `docs/admin/`    | People installing and operating amberscope | Lightweight (no autodoc) — this guide lives here |
| `dev`   | `docs/dev/`      | People developing amberscope itself   | Heavy (imports the full package via `sphinx_automodapi`) |

Both `user` and `admin` deliberately do **not** import the `amberscope` package — their `conf.py` loads only `myst_parser` and `sphinx_copybutton` (plus mermaid support for `user`), so they build in seconds without the scientific stack (MDAnalysis, prolif, plotly, pandas). `dev` is heavy for one reason only: `sphinx_automodapi` imports every documented
`amberscope` module to generate the `python/` API reference. There is no Graphviz, and no setup
hook — setting `AMBERSCOPE_DOCS_SKIP_API=1` excludes `python/**` and the dev guide builds from the
Sphinx toolchain alone.

This structural rule is fundamental: an admin reading about how to install amberscope should not need amberscope installed to read the page. Cross-guide links (see below) are plain bold text, never Sphinx roles, because each guide builds independently.

## Build command and CI deployment

The docs are published to two places, because they have different constraints.

**DocHub** (`.github/workflows/docs-to-s3.yml`) is the canonical site: the shared
`attmos-docs-private` S3 bucket behind CloudFront/Cognito, the same place amberstudio publishes to.
It builds **all three guides in full, including the dev guide's `python/` API reference**. Pushes to
`main` publish rolling docs at `amberscope/dev/<guide>/`; a version tag publishes to
`amberscope/releases/amberscope-<version>/<guide>/` and registers the version with DocHub. Pull
requests build only.

The tag-registration payload is emitted immediately after the S3 sync step, before the CloudFront
invalidation. The workflow now follows the shared DocHub example more closely: it computes
`VERSION="${{ github.ref_name }}"`, derives `VERSION_ID="${VERSION#*-}"`, and posts guides in the
order `user`, `dev`, `admin`. amberscope tags are `v` plus the version, like `v0.2.0`, so the `${VERSION#*-}`
expansion is currently a no-op here but keeps the payload template aligned with repositories whose
tags include a project prefix.

That workflow checks out **ATTMOS/amberstudio** and installs it from source before installing
amberscope, so the docs are built against amberstudio's source rather than its PyPI release.
Checking out the sibling repository mirrors how the amberform worktrees already work locally.

**GitHub Pages** (`.github/workflows/pages.yml`) is the public copy, at
<https://piskuliche.github.io/amberscope/>. It runs only in the public mirror
`piskuliche/amberscope`, on every push of `main` that the mirror receives, and publishes the user
and dev guides; the admin guide is not published. It installs amberstudio from PyPI, so the dev
guide's API reference is built against the released amberstudio.

**GitLab Pages** (`.gitlab-ci.yml`) is a second copy, served from the RutgersLBSR mirror and built
from `main`. It builds the same three guides in full, the `python/` API reference included.

It can do that because amberstudio, while absent from public PyPI, **is** on this GitLab instance:
the job installs it from the package registry of `RutgersLBSR/amberstudio` using `CI_JOB_TOKEN`,
then installs `amberscope[docs]` on top. Everything else resolves from public PyPI —
`UV_EXTRA_INDEX_URL` points there, and uv gives extra indexes priority over the default one, so
only amberstudio itself falls through to the registry:

```bash
export UV_INDEX_URL="https://gitlab-ci-token:${CI_JOB_TOKEN}@${CI_SERVER_HOST}/api/v4/projects/82732543/packages/pypi/simple"
uv pip install -e ".[docs]"
for guide in dev admin user; do
  sphinx-build -b html -W --keep-going "docs/$guide" "public/$guide"
done
cp docs/_landing/index.html public/index.html
```

`82732543` is the numeric project ID of `RutgersLBSR/amberstudio` — the PyPI simple index is
addressed by ID, not by path. It is a stable, non-secret fact about a sibling project, so it lives
in the file rather than in a CI/CD variable. The job also installs `build-essential`, because
`parmed` (pulled in by amberstudio) ships no wheel and compiles a C++ extension from its sdist on
this slim image.

One piece of configuration does live outside the file, and the job fails without it: the
**job-token allowlist** on `RutgersLBSR/amberstudio` (Settings → CI/CD → Job token permissions)
has to include this project. Otherwise the index answers 401/403 and the install fails.

The registry carries only versions amberstudio has tagged and published, so Pages tracks its latest
release rather than its `dev` branch. Both sites now carry the same content; DocHub remains the
canonical, access-controlled one. The build order is `dev`, `admin`, `user` — heavy guide first, so
errors surface fastest. Both jobs remove `docs/dev/api` before building: `automodapi` regenerates those stubs on every run,
and leftovers become orphaned pages that `-W` treats as errors.

### Secrets and variables

The DocHub workflow needs the same configuration as amberstudio's, plus one more:

| Name | Kind | Purpose |
|---|---|---|
| `AMBERSTUDIO_READ_KEY` | secret | Private half of a read-only **SSH deploy key** on `ATTMOS/amberstudio`, passed to `actions/checkout` as `ssh-key:` for the source install (`.github/workflows/docs-to-s3.yml:86`). **amberscope-specific.** |
| `AWS_DOCS_DEPLOY_ROLE` | secret | Role assumed via OIDC to write to the docs bucket |
| `AWS_DOCS_PRIVATE_S3_BUCKET` | secret | Destination bucket |
| `AWS_CLOUDFRONT_DOCS_DISTRIBUTION_ID` | secret | Distribution to invalidate after a sync |
| `DOCHUB_DEPLOY_TOKEN` | secret | `x-api-key` for version registration |
| `DOCHUB_BASE_URL` | variable | DocHub API base URL |

Without `AMBERSTUDIO_READ_KEY` the checkout step fails and no guide is built.

## Building guides locally

`docs/Makefile` is a thin dispatcher over the three guides (CI does **not** use it — CI calls `sphinx-build` directly per guide):

```bash
cd docs
make user     # build only the User Guide -> docs/build/user
make admin    # build only the Admin Guide -> docs/build/admin
make dev      # build only the Dev Guide -> docs/build/dev (imports amberscope; heavier)
make all      # build all three
make clean    # remove docs/build/
```

`docs/Makefile` is the only Makefile in the docs tree; the individual guide directories have none.
To build one guide the way CI does, call `sphinx-build` directly with `-W` (see below).

## Why `-W`: CI is stricter than a local build

CI builds every guide with `sphinx-build -W` (the `-W` flag turns **warnings into hard errors** — dangling cross-references, orphaned pages not reachable from any toctree, duplicate labels, and similar Sphinx warnings all fail the CI build). Plain local builds (via the Makefile targets above, or `sphinx-build` without `-W`) will happily emit a warning and still produce output.

A guide that "builds fine" locally can therefore fail in CI. When debugging a CI docs failure, reproduce with `-W` explicitly:

```bash
sphinx-build -W -b html docs/admin docs/build/admin
```

## Cross-guide references: always plain bold text

Because each guide is an independent Sphinx project, a `{doc}` or `{ref}` role pointing across guide boundaries cannot resolve. Under CI's `-W`, an unresolved role becomes a build failure. **Always write cross-guide references as plain bold text:**

- Write `**User Guide**`, not `{doc}/user/index`.
- Write `**Admin Guide**`, not `{doc}/admin/index`.
- Write `**Dev Guide**`, not `{doc}/dev/index`.

Within a single guide, `{doc}` is fine and preferred. The rule is about crossing boundaries between independent Sphinx builds.

This rule covers the three **amberscope** guides. References into **amberstudio's** Dev Guide are a
different mechanism — see the next section.

## The committed amberstudio inventory

`docs/user/conf.py` and `docs/dev/conf.py` enable `sphinx.ext.intersphinx` (a Sphinx-core
extension, no new dependency) with one mapping:

```python
_AMBERSTUDIO_DOCS_URL = os.environ.get(
    "AMBERSCOPE_AMBERSTUDIO_DOCS_URL",
    "https://rutgerslbsr.gitlab.io/amberstudio/dev/",
)
intersphinx_mapping = {
    "amberstudio": (_AMBERSTUDIO_DOCS_URL, "../_inventories/amberstudio-dev/objects.inv"),
}
```

Pages then write ordinary py-domain roles, e.g.
`` {py:class}`~amberstudio.flows.FlowABFEProduction` ``. The `:class:` roles already present in
amberscope docstrings (`rerun/__init__.py` and friends) start resolving in dev-guide builds for
free.

The **admin** guide has no mapping: no admin page references the amberstudio API.

### Why the inventory is committed rather than fetched

The second element of the mapping tuple is a **local file path**, resolved relative to each guide's
srcdir — which is why the same `../_inventories/...` string works from both `docs/user` and
`docs/dev`. It is committed to the repository because no build environment can be assumed to reach
amberstudio's docs: both the GitLab Pages site and DocHub are auth-gated, and neither the GitHub
Actions runner, the GitLab Pages job, nor a developer's laptop is guaranteed network access to
them. The URL is only where a reader *lands* when clicking a resolved reference; it is **not** a
public site, and should not be described as one. Override it per deployment with
`AMBERSCOPE_AMBERSTUDIO_DOCS_URL`.

### Refresh procedure

```bash
sphinx-build -W -b html ../amberstudio/docs/dev ../amberstudio/docs/build/dev
cp ../amberstudio/docs/build/dev/objects.inv docs/_inventories/amberstudio-dev/
python -m sphinx.ext.intersphinx docs/_inventories/amberstudio-dev/objects.inv | head
```

Then update the provenance table in `docs/_inventories/README.md` (amberstudio commit, copy date).

### The failure mode, stated explicitly

**A stale inventory does not fail the build.** Neither the user nor the dev guide sets
`nitpicky = True`, so an unresolved py-domain reference degrades to plain text and emits no
warning — `-W` never sees it. Renaming or removing an amberstudio class would silently turn
every link to it into an unstyled word.

Two things mitigate that blind spot: the refresh procedure above, and
`tests/docs/test_intersphinx_inventory.py`, which loads the committed file and asserts a set of
sentinel symbols (`amberstudio.flows.FlowABFEProduction` / `FlowCBFEProduction` /
`FlowRBFEOptProduction`, `amberstudio.worknodes.MDRun` / `LambdaMDRun` / `S3Backup`) are still in
it. That test runs with the ordinary `pytest` suite.

## Documentation dependencies

There are deliberately **two** dependency sets, and they are not interchangeable.

`docs/requirements.txt` is the Sphinx toolchain alone — no amberscope, no amberstudio. Neither CI
job uses it any more, now that both build the guides in full; it exists for anyone who wants the
prose without amberstudio and the scientific stack behind it. It is not a duplicate of the `docs`
extra; keep it that way.

The `docs` extra in `pyproject.toml` installs the same toolchain *and* amberscope itself, which is
what the dev guide's API reference needs. This is what both CI jobs and a normal development
environment use:

```bash
pip install -e ".[docs]"          # needs amberstudio importable
```

If amberstudio is not available in your environment, build the prose instead — a local convenience, not a CI mode:

```bash
pip install -r docs/requirements.txt
AMBERSCOPE_DOCS_SKIP_API=1 make -C docs all
```
