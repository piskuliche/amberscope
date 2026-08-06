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

The CI job in `.gitlab-ci.yml` (lines 57–85) builds and publishes all three guides to GitLab Pages. It loops over the three guides and builds each independently:

```bash
for guide in dev admin user; do
  sphinx-build -b html -W --keep-going "docs/$guide" "public/$guide"
done
cp docs/_landing/index.html public/index.html
```

The order is `dev`, `admin`, `user` (heavy guide first, so errors surface fastest). This publishes the User Guide to `public/user/`, the Admin Guide to `public/admin/`, the Dev Guide to `public/dev/`, and a landing page at `public/index.html`.

The job also cleans up regenerated autodoc stubs before each build (`rm -rf docs/dev/api`) to prevent orphaned pages, which would otherwise cause a build failure under `-W`.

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

Docs dependencies come from the `docs` extra in `pyproject.toml` (line 49):

```python
docs = [
    "sphinx",
    "sphinx_rtd_theme",
    "readthedocs-sphinx-search",
    "furo",
    "myst_parser",
    "sphinxcontrib-mermaid",
    "sphinx-automodapi",
    "sphinx-copybutton",
    "sphinx-inline-tabs",
]
```

The old `docs/source/requirements.txt` was removed in the docs split as a duplicate. Install the docs extra to build any guide locally:

```bash
pip install amberscope[docs]
```
