# Documentation Pipeline

This page documents amberscope's documentation build-and-publish pipeline for whoever has to maintain or debug it. It does not address end users reading the guides.

## The three guides

Documentation is split into three audience-scoped Sphinx projects, each with its own `conf.py` and its own directory under `docs/`:

| Guide   | Source directory | Audience                              | Builds          |
|---------|------------------|---------------------------------------|-----------------|
| `user`  | `docs/user/`     | People running amberscope             | Lightweight (no autodoc) |
| `admin` | `docs/admin/`    | People installing and operating amberscope | Lightweight (no autodoc) — this guide lives here |
| `dev`   | `docs/dev/`      | People developing amberscope itself   | Heavy (imports the full package via `sphinx_automodapi`) |

Both `user` and `admin` deliberately do **not** import the `amberscope` package — their `conf.py` loads only `myst_parser` and `sphinx_copybutton` (plus mermaid support for `user`), so they build in seconds without the scientific stack (MDAnalysis, prolif, plotly, pandas). `dev`'s `conf.py` has a setup hook that imports `amberscope` modules to draw flow diagrams via Graphviz, which is why the import heavy.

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
order `user`, `dev`, `admin`. amberscope tags are bare versions like `0.2.0`, so the `${VERSION#*-}`
expansion is currently a no-op here but keeps the payload template aligned with repositories whose
tags include a project prefix.

That workflow checks out **ATTMOS/amberstudio** and installs it from source before installing
amberscope. It has to: amberscope depends on amberstudio, and amberstudio is published only to a
private GitLab package registry, not to PyPI, so `pip install amberscope` cannot resolve it on a
clean runner. Checking out the sibling repository mirrors how the amberform worktrees already work
locally and avoids putting registry credentials in a second CI system.

**GitLab Pages** (`.gitlab-ci.yml`) is a second copy served from the RutgersLBSR mirror. It has no
credentials for the private registry, so it installs only the Sphinx toolchain from
`docs/requirements.txt` and sets `AMBERSCOPE_DOCS_SKIP_API=1`, which drops the `python/` API
reference — the only part of any guide that imports amberscope:

```bash
uv pip install -r docs/requirements.txt
export AMBERSCOPE_DOCS_SKIP_API=1
for guide in dev admin user; do
  sphinx-build -b html -W --keep-going "docs/$guide" "public/$guide"
done
cp docs/_landing/index.html public/index.html
```

So the Pages site carries every prose page and the DocHub site additionally carries the generated
API reference. The order is `dev`, `admin`, `user` — heavy guide first, so errors surface fastest.
Both jobs remove `docs/dev/api` before building: `automodapi` regenerates those stubs on every run,
and leftovers become orphaned pages that `-W` treats as errors.

### Secrets and variables

The DocHub workflow needs the same configuration as amberstudio's, plus one more:

| Name | Kind | Purpose |
|---|---|---|
| `AMBERSTUDIO_READ_TOKEN` | secret | Read access to `ATTMOS/amberstudio` for the source install. **amberscope-specific.** |
| `AWS_DOCS_DEPLOY_ROLE` | secret | Role assumed via OIDC to write to the docs bucket |
| `AWS_DOCS_PRIVATE_S3_BUCKET` | secret | Destination bucket |
| `AWS_CLOUDFRONT_DOCS_DISTRIBUTION_ID` | secret | Distribution to invalidate after a sync |
| `DOCHUB_DEPLOY_TOKEN` | secret | `x-api-key` for version registration |
| `DOCHUB_BASE_URL` | variable | DocHub API base URL |

Without `AMBERSTUDIO_READ_TOKEN` the checkout step fails and no guide is built.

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

Each guide also has its own `Makefile` (`docs/user/Makefile`, `docs/admin/Makefile`, `docs/dev/Makefile`) if you want to build a single guide from inside its own directory using the conventional Sphinx `make html` idiom.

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

## Documentation dependencies

There are deliberately **two** dependency sets, and they are not interchangeable.

`docs/requirements.txt` is the Sphinx toolchain alone — no amberscope, no amberstudio. This is what
the GitLab Pages job installs, and it is why that job can run without private-registry credentials.
It is not a duplicate of the `docs` extra; keep it that way.

The `docs` extra in `pyproject.toml` installs the same toolchain *and* amberscope itself, which is
what the dev guide's API reference needs. Use it locally and in the DocHub workflow:

```bash
pip install -e ".[docs]"          # needs amberstudio importable
```

If amberstudio is not available in your environment, build with the API reference skipped instead:

```bash
pip install -r docs/requirements.txt
AMBERSCOPE_DOCS_SKIP_API=1 make -C docs all
```
