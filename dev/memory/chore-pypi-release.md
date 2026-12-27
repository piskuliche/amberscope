# chore-pypi-release — worker memory

Makes amberscope publishable on PyPI: packaging fixes and a tag-triggered publish workflow.

## Shipped
- EDIT `pyproject.toml` — wheel packages moved to `[tool.hatch.build.targets.wheel]`; sdist limited to `src/amberscope`, `pyproject.toml`, `README.rst`, `LICENSE.txt`; `amberstudio>=1.1.3`.
- EDIT `.github/workflows/docs-to-s3.yml`, `.gitlab-ci.yml` — accept `v`-prefixed tags.
- ADD  `.github/workflows/publish-pypi.yml` — `v`-prefixed version tag on `main`, once mirrored to piskuliche/amberscope, builds, checks and uploads through PyPI trusted publishing (environment `pypi`).
- EDIT `docs/admin/environment-install.md`, `docs/admin/docs-pipeline.md` — release section; amberstudio is on PyPI.

## Gotchas & decisions
- With `packages` under `[tool.hatch.build]` the sdist was rewritten without `src/`, so a wheel built from the sdist (what `python -m build` does) held no Python files.
- Unrestricted, the sdist also shipped `dev/`, `.claude/`, `CLAUDE.md`, docs and tests.
- Tags are `v` plus the version (`v0.1.0`). The GitLab publish job and the docs workflow assumed bare versions and are changed to match.

## Operator / infra gate
- NOT done here: registering the pending trusted publisher for `amberscope` on PyPI (owner piskuliche, repository amberscope, workflow `publish-pypi.yml`, environment `pypi`), creating the `pypi` GitHub environment in the piskuliche/amberscope mirror, and pushing the first tag.

## Validation
- 1526 tests pass against amberstudio 1.1.3 from PyPI; wheel built with `python -m build` holds 54 modules, installs into an empty venv with PyPI dependencies only, imports, and provides `scopererun`.

## Promotion candidates
- [RESOURCES] PyPI release path: project `amberscope`; publishing repository `piskuliche/amberscope` (mirror); workflow `publish-pypi.yml`; GitHub environment `pypi`; trigger = `v`-prefixed version tag on `main` — the trusted publisher on PyPI must name exactly these four.
- [SKILL:operator] A PyPI release is a `v`-prefixed version tag on `main`; `publish-pypi.yml` runs in the piskuliche/amberscope mirror and uploads by trusted publishing from its `pypi` environment — the same tag triggers the GitLab registry job and the docs release.
- [SKILL:techlead] hatch `packages` belongs under `[tool.hatch.build.targets.wheel]`, never `[tool.hatch.build]` — otherwise a wheel built from the sdist is empty.
