# Tree-mode skills

Governs: `dev/claude-skills/**`

## Canonical facts

- **Skill size budget — MECHANICAL.** Budgets are enforced by `skilllint` (C4); in legacy-mode the 16,000-byte warning is the signal to migrate. The linter lives in project-manager as `client/skilllint.py`; the budget table is the toolkit README's `Tree-mode skills` section (C4 of that contract). It runs at FOLD time, by the single-writer Curator — never mid-wave, never by a parallel worker — and, in a pm-managed project, again as the `skilllint_clean` completion gate on the fold dispatch. There is no `ARCHIVE.md` eviction step: an over-budget skill is compacted, then split (see **Tree-mode skills** below).

*(Kept inside `Canonical facts` deliberately: Rupert maps this section to blocking severity, and these rules are a contract, not a suggestion.)*

- **A skill is tree-mode IFF a `references/` directory exists** inside `dev/claude-skills/<actor>/`; without one it is **legacy-mode** and the fold behaves exactly as the rest of this skill describes. Tree-mode layout:

  ```
  dev/claude-skills/<actor>/
  ├── SKILL.md          # router: scope, universal invariants, routing table
  ├── GAPS.md           # volatile "not built / partly built" status, with probes
  └── references/
      └── <leaf>.md     # flat; no subdirectories
  ```

  `RESOURCES.md` is unchanged — one per repo, at the repo root, still the only home for VALUEs. Ledgers are never skill content: `dev/claude-skills/_migration/<actor>-ledger.md` and `dev/claude-skills/_prune/<actor>-<YYYY-MM-DD>.md`.
- **Leaf names never equal `SKILL.md`** and match `^[a-z0-9][a-z0-9-]*\.md$`; actor directory names match `^[a-z0-9][a-z0-9-]*$`. Rupert's watcher lists every `SKILL.md` down to depth 3, so a leaf by that name would be injected into reviews as if it were an actor skill; and a name outside the grammar is not an actor to the linter, the routing table or the fold gate.
- **For each learned item the fold turn MUST:** (1) classify — value → `RESOURCES.md`; unbuilt or partly built status → `GAPS.md` with a probe; rule → the leaf whose `Governs` globs match the code the rule is about, or a `(topic)` leaf only if no path applies; universal invariants only if path-independent and the 20-bullet cap allows; (2) **merge, don't append** — rewrite an existing bullet on the same rule; (3) **delete on supersede** — never strike through;
- **…and, continuing the same list:** (4) **overflow = compact, then split** — compact the leaf per C3, and if still over the error budget split it along a sub-glob boundary and update the routing table in the same commit; (5) run `python3 <PM resolved to its absolute path>/client/skilllint.py <skill-dir> --repo-root .` last (the permission profile matches absolute paths only, never the `$PM` literal) and fix until it exits 0.
- **C3 and C4 above are the leaf format and the budget table**, both stated in the toolkit README's `Tree-mode skills` section; the router and leaf formats are templated at `skills/router-SKILL.template.md` and `skills/leaf.template.md`.
- **The fold never sweeps a leaf for stale content.** It deletes only what the item it is folding supersedes (step 3). Sweeping is the prune pass, a separate turn with its own ledger.

<!-- claude-toolkit: template=skills/curator-tree/references/tree-mode.md.template hash=ff5fa0280db2 rendered=2026-12-03 — provenance stamp; scripts/check-sync.sh compares it against the current template. Do not edit. -->
