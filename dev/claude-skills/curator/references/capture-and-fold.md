# Capture and fold

Governs: `dev/memory/**`

## Canonical facts

- **Three tiers, one discriminator — VALUE vs RULE:**
  - A **VALUE** (a fact about the deployed world you copy verbatim: a resource ID/ARN/endpoint, a secret name or JSON shape, a numeric config such as memory/timeout/cron, or a provisioning/operation runbook) lives **once** in the resource ledger. A SKILL carries only an identifying handle/pointer, never the value. On a SKILL-vs-ledger conflict, the **ledger wins**.
  - A **RULE** (a generalizable fact about how we act: a convention, invariant, anti-pattern, or code/test/deploy pattern) lives in the **actor SKILL.md** whose `Scope` owns it (route via `INDEX.md`). A **WHY / decision-not-to-fix** lives in **Historian**. A fact every actor needs also earns one line in `INDEX.md` cross-cutting — immutable invariants only, never moving values.
  - A **MIXED** fact is **split**: the value to the ledger, the rule/pointer to the SKILL. Never copy a value into a SKILL.
- **Capture is two-step (single-writer fold).** During a wave a worker records everything only in its own `dev/memory/<branch>.md`, tagging each reusable fact in the `## Promotion candidates` block; it does NOT edit a SKILL.md or the ledger. Between waves a single Curator session folds the tagged lines into the durable tiers as one commit.
- **Fold target = the branch the NEXT wave is cut from** (the integration/epic branch during a live multi-wave effort; the mainline only between efforts). After folding a note, mark it (`git mv` to `dev/memory/folded/`, creating that dir if absent) so a note left in the root means open debt.
- **Harvest is block-scoped + case-insensitive** (so a tagged line outside the block is not picked up, and a title-case actor slug is not silently dropped): `awk 'FNR==1{f=0} /^## Promotion candidates/{f=1;next} /^## /{f=0} f' dev/memory/*.md | grep -iE '^- \[(SKILL:[a-z0-9-]+|RESOURCES)\]' | sort -u` (drops `[none]` scratch).

## Conventions

- Every code-bearing unit PR ships `dev/memory/<branch>.md`, created from `dev/memory/_TEMPLATE.md`, with its three required sections filled (title+purpose, `## Shipped`, `## Promotion candidates`). Every Promotion line matches `- [DEST] <fact> — <where>`, DEST ∈ {`RESOURCES`, `SKILL:<actor>`, `none`}; if nothing is reusable, exactly `- [none] nothing reusable this unit`.
- A fact re-derived but expected to already be in a SKILL gets ` (RE-DERIVED — was missing)` appended — the per-wave count of these is the fold-health metric.
- **The fold PR body reports fold health:** the wave's RE-DERIVED count (the tally of ` (RE-DERIVED — was missing)` markers across the notes harvested this fold) and the `skilllint` result — its exit status plus every `WARN` line it printed, verbatim; "RE-DERIVED: 0, skilllint: clean" is a valid report. In legacy-mode the report quotes the L0 size warning if there is one, because that warning is the migration signal.
- **Direct edits to a SKILL.md or the resource ledger are allowed ONLY for a lone single-writer session** — an infra/operator gate, a dedicated skills-refresh, or the between-wave Curator fold itself. A parallel wave worker is never a lone session, even for a single-unit wave.
- **A fold reconciles, it does not merely append.** Before promoting a fact, check it against what the destination file already says *and* against current reality. A candidate that contradicts existing skill text means the skill is **stale**: rewrite the stale claim in the same commit rather than leaving both versions to be read side by side. Read each destination end-to-end while folding — drift is invisible from the harvest list alone, which shows only the incoming facts. (Origin: affinity-rxiv's first fold, where 6 of 97 promoted facts contradicted existing skill text.)
- The REVIEWER review-flag (see `dev/memory/_TEMPLATE.md` for its exact syntax) is for the review's DURATION only: Rupert re-flags it on every subsequent pass as a trust-boundary report, and glossing it inline (arguing the finding's own innocence) reads as defensive and draws a second flag. Delete the flag once the finding is answered — a consumed flag left in the note is a permanent recurring advisory, not a record worth keeping.
- A dispatch or request that names the file to fix can be wrong about the REPO it lives in — reconcile the named symbols against the filesystem before implementing. When they turn out to live in a sibling repo, do the audit anyway and hand the result over as that repo's work item (in a pm-managed project, a pm request per Register A7) rather than either skipping it or writing across the repo boundary.

## Anti-patterns

- **A value masquerading as a pointer.** Writing a VALUE — resource ID/ARN/endpoint, secret name/JSON shape, or numeric config — into any `dev/claude-skills/<actor>/SKILL.md` beyond an identifying handle. The value belongs in the resource ledger; the SKILL points at it.
- **A parallel unit PR editing a SKILL.md or the resource ledger directly.** Collides with the single-writer fold and re-introduces a write race. Capture in `dev/memory/<branch>.md`; let the fold promote.
- **An empty or malformed `## Promotion candidates` block** on a code PR (no `- [DEST] …` line, or a DEST outside the grammar / an unknown `<actor>`). The fold harvests by grep — a malformed line is silently lost.
- **Skipping the between-wave fold.** Strands wave-N knowledge so wave N+1 re-derives it. It also compounds: the longer the gap, the more later notes re-derive what earlier ones already learned, and the more drift the eventual fold has to reconcile.
- **Appending a promoted fact beside skill text that contradicts it.** Leaves the file asserting both, and a reader has no way to tell which is current. Fix the stale claim in the same commit.

## Pointers

- `dev/memory/_TEMPLATE.md` (the note shape); `dev/memory/folded/` (harvested notes).
- `dev/claude-skills/INDEX.md` (actor routing + cross-cutting invariants).
- The resource ledger: `RESOURCES.md` (if present) or `operator/SKILL.md` `Canonical facts`.
- `ORCHESTRATION.md` (the phased wave protocol + the between-wave fold gate, if this repo runs it).
- Shipped by claude-toolkit as the standard, generic capture protocol. Repo-specific routing nuances (which actor owns a borderline domain) are resolved via `INDEX.md` `Scope`.

<!-- claude-toolkit: template=skills/curator-tree/references/capture-and-fold.md.template hash=6ab86945dcf7 rendered=2026-12-03 — provenance stamp; scripts/check-sync.sh compares it against the current template. Do not edit. -->
