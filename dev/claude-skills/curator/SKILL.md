---
name: amberscope-curator
description: Use when capturing or promoting a discovered fact — deciding whether it belongs in the repo's resource ledger (a VALUE), an actor SKILL.md (a RULE), or only in dev/memory; writing a worker-memory note; or running the between-wave fold. Owns the knowledge-capture protocol.
---

# Curator — amberscope

## Scope
The knowledge-capture protocol: the durable tiers (the repo's **resource ledger** for VALUEs, the per-actor `dev/claude-skills/<actor>/SKILL.md` for RULEs, and `dev/memory/<branch>.md` for in-flight capture), the worker-memory note, and the single between-wave fold. Applies to **every** PR — capture is cross-cutting, not one file domain. This skill is self-contained; if the repo runs the phased wave workflow, `ORCHESTRATION.md` shows how the fold fits the waves.

## How to read this skill

Do not read every file. Match the paths you will touch against the routing table and read only the matching leaves, plus any `(topic)` leaf whose "Read when" applies. If you were handed an explicit leaf list, read those first. Before relying on a platform feature you have not seen in code, check `GAPS.md`. Values live in `RESOURCES.md`.

## Universal invariants

- **The resource ledger** is where VALUEs live: `RESOURCES.md` if the repo keeps one, otherwise the `operator/SKILL.md` `Canonical facts` section. Pick one and be consistent. → references/capture-and-fold.md
- **Three tiers, one discriminator — VALUE vs RULE:** → references/capture-and-fold.md
- Capture is two-step: during a wave a worker records only in its own `dev/memory/<branch>.md` and tags each reusable fact; between waves one Curator session folds the tagged lines in. → references/capture-and-fold.md
- The fold target is the branch the NEXT wave is cut from, and a folded note is moved to `dev/memory/folded/` — a note left at the root means open debt. → references/capture-and-fold.md
- Harvest the Promotion blocks case-insensitively and block-scoped; the one-line grep COUNTS candidates and must never be used to read them. → references/capture-and-fold.md
- Skill size budgets are mechanical, enforced by `skilllint` at fold time; an over-budget skill is compacted, then split — there is no eviction step. → references/tree-mode.md
- A skill is tree-mode IFF a `references/` directory exists; leaves are flat, never named `SKILL.md`, and every leaf is reachable from the routing table. → references/tree-mode.md

## Routing table

<!-- pm:routes:begin -->
| Leaf | Governs | Read when |
|---|---|---|
| references/capture-and-fold.md | `dev/memory/**` | routing a discovered fact to its tier, writing or harvesting a Promotion block, or running the between-wave fold itself |
| references/tree-mode.md | `dev/claude-skills/**` | migrating, splitting, linting or folding into a tree-mode skill directory |
<!-- pm:routes:end -->

<!-- claude-toolkit: template=skills/curator-tree/SKILL.md.template hash=045f0fde8ee2 rendered=2026-12-03 — provenance stamp; scripts/check-sync.sh compares it against the current template. Do not edit. -->
