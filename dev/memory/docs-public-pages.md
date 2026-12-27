# docs-public-pages — worker memory

Publishes the user and dev guides publicly through GitHub Pages from the public mirror, and points the package links there.

## Shipped
- ADD  `.github/workflows/pages.yml` — builds `docs/user` and `docs/dev` and deploys them to GitHub Pages; runs only in `piskuliche/amberscope`.
- EDIT `pyproject.toml` — Documentation, Issues and Source URLs point at the public mirror and its Pages site.
- EDIT `README.rst`, `docs/admin/docs-pipeline.md` — public docs address; the Pages pipeline.

## Gotchas & decisions
- ATTMOS/amberscope stays private; the mirror `piskuliche/amberscope` is public and is where PyPI publishing and Pages run.
- The admin guide is not published (it describes internal pipelines).
- The Pages build installs amberstudio from PyPI, not from source; both guides build with `-W` against amberstudio 1.1.3.
- PyPI shows the new links only from the next release on.

## Operator / infra gate
- NOT done in this PR: making `piskuliche/amberscope` public and enabling Pages there with source "GitHub Actions".

## Validation
- `sphinx-build -W` for `docs/user` and `docs/dev` in an empty venv with PyPI dependencies only; admin guide builds with `-W`.

## Promotion candidates
- [RESOURCES] Public docs: https://piskuliche.github.io/amberscope/ (user guide at `/user/`, dev guide at `/dev/`); built by `pages.yml` in the public mirror `piskuliche/amberscope` on each mirrored push of `main`.
- [SKILL:librarian] The public Pages site carries the user and dev guides only; anything a public reader needs must not live only in the admin guide.
