# Committed intersphinx inventories

This directory holds **committed snapshots** of other projects' Sphinx object inventories, so that
`{py:class}` / `{py:func}` references into their API can resolve at build time without any network
access or credentials.

## `amberstudio-dev/objects.inv`

| Field | Value |
|---|---|
| Sphinx project | `AmberStudio Developer Guide` |
| Source | `amberstudio/docs/dev` (the sibling amberform worktree) |
| amberstudio commit | `a8533130afdefa6372fdde95736991505e603fcb` (branch `ci/pages-build-toolchain`, 2026-08-18) |
| Copied on | 2026-08-28 |
| Consumed by | `docs/user/conf.py` and `docs/dev/conf.py` (`intersphinx_mapping["amberstudio"]`) |

The Admin Guide deliberately does **not** map it: it never references the amberstudio API.

### Why committed rather than fetched

Every environment that builds these docs — the DocHub GitHub Actions workflow, the GitLab Pages
job, and a developer's laptop — would otherwise have to reach an authenticated docs site to fetch
`objects.inv`. Both published sites are access-controlled, so a network fetch would need
credentials in each build environment, and would make the build fail (or silently degrade) whenever
the site is unreachable. A committed file resolves identically everywhere and is reviewable in a
diff.

The URL in `conf.py` is only the **link base** — where a reader lands when clicking a resolved
reference. It is overridable per deployment with `AMBERSCOPE_AMBERSTUDIO_DOCS_URL`.

### Refreshing

Rebuild amberstudio's dev guide from the sibling worktree, copy the inventory, and eyeball it:

```bash
sphinx-build -W -b html ../amberstudio/docs/dev ../amberstudio/docs/build/dev
cp ../amberstudio/docs/build/dev/objects.inv docs/_inventories/amberstudio-dev/
python -m sphinx.ext.intersphinx docs/_inventories/amberstudio-dev/objects.inv | head
```

Then update the table above (commit hash and copy date) and re-run
`pytest tests/docs/test_intersphinx_inventory.py`, which asserts a handful of sentinel symbols are
present.

### The failure mode to know about

Neither the user nor the dev guide sets `nitpicky = True`, so an **unresolved** `py`-domain
reference does not fail `sphinx-build -W`: it degrades quietly to plain text. A stale inventory
therefore turns links into unstyled words without breaking any build. That is why the sentinel
test exists, and why the refresh procedure is written down rather than left to memory.
