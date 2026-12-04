# ORCHESTRATION.md — amberscope Multi-Agent Orchestration Protocol

> The protocol for parallel, wave-based development in this repo (`/batch`
> workers, agent-view sessions, headless runs). `CLAUDE.md` points here; read
> this before running any multi-worker wave or capturing knowledge. Anything an
> autonomous worker needs to behave correctly without a human watching belongs
> here. The knowledge-capture half is also enforced via the **Curator** skill
> (`dev/claude-skills/curator/SKILL.md`), which Rupert reads on every PR.

-----

## 0. Mental model (read first)

- **Context is RAM; the repo is disk.** Anything you would be sad to lose on a
  crash must be written to disk before you stop. Sessions are stateless workers;
  the repo is the single source of truth.
- Parallel workers **coordinate through files, never by talking to each other.**
  Do not pass conversation state between sessions by hand.
- **Subagents and `/batch` workers are fire-and-forget.** They report results
  back to the conversation that spawned them once, then terminate. They are NOT
  a supervised pool you can redirect mid-run. Plan around this.
- Protecting context is the point of parallelism here. Keep each worker's scope
  narrow so its context window stays clean.
- **The human is the controller.** Review, approval, merge, and any infra
  mutation are human gates by design, not steps to automate away. At 4-8 workers
  the bottleneck is review, and that is correct.

-----

## 0.5 Repository layout (orchestration directories)

These directories are part of the orchestration contract. Track them in git so
every worktree inherits them. Do not delete or relocate them.

- `dev/plans/<feature>.md` — Implementation plans as checkbox lists, one box per
  file-disjoint unit. Authored in Phase 0, checked off as work completes. The
  coordination surface across context resets.
- `dev/memory/<branch>.md` — Per-worker scratch memory. Each parallel worker
  writes ONLY to its own branch's file (zero contention). Created from
  `dev/memory/_TEMPLATE.md`; its `## Promotion candidates` block is the
  machine-foldable surface the single between-wave step harvests (sections 3, 4, 6).
- `dev/memory/folded/` — Harvested notes are `git mv`'d here after the fold, so a
  note left in `dev/memory/` root means open debt.
- `dev/claude-skills/<actor>/SKILL.md` — Durable per-actor working memory (the
  RULE tier) read by every session on startup. The master copy is on the mainline
  *between* efforts; during a live multi-wave effort the authoritative copy for
  that effort's workers is on the integration/epic branch until it merges. Single
  writer only (section 3). `dev/claude-skills/INDEX.md` routes between actors;
  `dev/claude-skills/curator/SKILL.md` owns the capture/fold protocol.
- The **resource ledger** — the VALUE tier (resource IDs/endpoints, secret
  names/shapes, numeric config, provisioning/operation runbooks): `RESOURCES.md`
  if the repo keeps one, else `dev/claude-skills/operator/SKILL.md` `Canonical
  facts`. A SKILL carries only a handle into it; on conflict, the ledger wins.

If a referenced directory is missing, create it (`mkdir -p`) before writing into
it; `.gitkeep` files keep the empty dirs tracked.

-----

## 1. The phased orchestration protocol

Work proceeds in **phases separated by gates**. Parallel work happens only inside
an implementation phase; anything dangerous, stateful, or judgment-laden is a gate
*between* phases, run once.

**This is the multi-unit path.** A single-unit task or an investigation takes the
**lightweight lane (§1.6)** instead - same gates, far less ceremony.

### Phase 0 - Design (human + advisory session) — effort: ultracode mode · model: Fable 5.1 if enabled, else Opus 5.5 (§1.5)

**Before anything, set `/effort` and `/model` per §1.5 and verify the ladder** - if
a level §1.5 names is missing, renamed, or new in your session's `/effort`, STOP
and ask the human to reconcile §1.5.

Cut an integration branch (e.g. `epic/<feature>`) off the mainline. On it, produce
`dev/plans/<feature>.md`: a checkbox list of units, each owning a **disjoint set
of files**. File-disjointness is the contract that makes the rest safe. If two
units would edit the same file, they are not independent - merge them or
serialize them.

Open a **draft PR** (integration branch → mainline) carrying the plan, and a
tracking **epic issue**. If the repo has a review bot (e.g. Rupert), request a
plan review on the draft PR and iterate the plan until the bot and the human are
satisfied, via the **bounded review loop** (§6: re-request explicitly, converge
early - approval, or no new blocking findings). The epic issue is the parent; per-unit issues (Phase 2) are its
children (two-level: one epic issue + one issue per file-disjoint unit).

### Phase 1 - Validate (one session) — effort: xhigh

A session reads the plan, explores the codebase, and confirms:

- the decomposition is sound and units are genuinely file-disjoint;
- no unit secretly depends on another's output;
- any infra/migration steps are identified and pulled OUT into gates (section 2).
  Use read-only subagents to explore directories in parallel - their ideal use.
  Session reports back GREEN or proposes a corrected decomposition.

### Phase 2 - Create issues (same session) — effort: high

Write one GitHub issue per unit, each a child of the epic issue. Each issue points
at its file slice, the relevant `dev/claude-skills/<actor>/SKILL.md`, and its plan
checkbox. Safe to automate.

### Phase 3 - Parallel implementation (`/batch` or agent-view sessions) — effort: high (set on the lead; workers inherit — never ultracode) · model: Opus 5.5 (Sonnet 5.5 for clearly mechanical units — never Fable)

4-8 workers, each in its own worktree, each implementing one issue:

- implement the unit, run tests for the changed area;
- capture findings in `dev/memory/<branch>.md` per section 6 (item 2) before the
  session ends;
- open a PR **targeting the integration branch** (not the mainline); address bot
  comments and CI failures on its own branch until green via the **bounded review
  loop** (§6: approval or no new blocking findings; autofix-PR style
  self-iteration is allowed WITHIN a worker's lifecycle);
- when an external control plane drives this repo (e.g. `project-manager`), make
  that PR **board-legible**. These are conventions, not correctness gates - the
  control plane's own completion gate is what guarantees linkage, so a missed
  line costs board currency while the PR is in review, never a wrong result:
  - **title:** `[<epic-slug>] U<w>.<n>: <title>`.
  - **body:** one line `Unit issue: <url>`, pointing at the unit issue Phase 2
    already created - link it, never open a second one.
  - **right after `gh pr create`,** link the PR to that issue. Resolve the
    control plane's root to an **absolute** path first - a headless lead turn's
    permission profile matches the literal command text, so an unexpanded
    `$PM/client/...` or a relative path is denied. **Substitute every placeholder
    below** - your project, the unit issue's repo and number, the real
    fully-qualified `<owner>/<repo>` of the PR, and the PR number `gh pr create`
    just printed. Copying the line verbatim writes nothing useful:

    ```bash
    /abs/path/to/project-manager/client/board.sh link-pr <project> <repo> <issue#> <owner>/<repo>#<pr#> || echo 'link-pr failed (non-fatal) - link it from the operator seat' >&2
    ```

    **The two repo slots are not the same argument.** The bare one is the repo the
    **unit issue** lives in; the one inside `<owner>/<repo>#<pr#>` is the repo the
    **PR** lives in, and that argument is fully qualified. `board.sh`'s own usage
    line spells them `<issue-repo>` and `<owner>/<pr-repo>#<n>`; they are the same
    string only while a repo delivers its own units, and nothing downstream will
    catch a swap for you.

    **Fail open, but stay visible.** Never let this call's exit status fail the
    unit - a board write that cannot happen is not a broken unit - yet do not
    swallow it with a bare `|| true` either: a diagnostic on stderr is what keeps
    an accumulating pile of unlinked PRs from being invisible. (It is a live
    failure mode, not a hypothetical: the subcommand is missing whenever the
    control plane's checkout predates it.)
  - do **not** hand-write board fields or milestones, and do **not** put
    `Closes #<n>` in a PR based on the integration branch: the host's auto-close
    keyword fires only for merges into the **default** branch, so on an `epic/*`
    base it promises a close that never happens. The issue is closed in Phase 6,
    when the unit actually lands.
- report completion. The worker then terminates - it does not wait for a
  controller to redirect it.
  Cap fan-out at **8**. Never raise autonomously. Cost scales ~linearly with
  worker count.

### Phase 4 - Review gate (HUMAN) — effort: n/a (human; bots set their own)

The human reads the green PRs. Pre-filtering bots may run first so the human only
sees what survived them, but final approval is human judgment. If a PR is off, the
fix is a NEW issue/worker or a direct edit - not "tell the old worker," which is
gone.

### Phase 5 - Serialized infra step, if any (HUMAN or one dedicated session) — effort: max · model: Fable 5.1 if enabled, else Opus 5.5 (§1.5)

Any must-happen-once, stateful, or irreversible operation - DB migrations, acting
on live infra/data, anything git cannot roll back - runs HERE: once, against the
real environment, **never inside a worktree**, gated behind explicit human
approval. This is never a parallel-worker task. Infra can **bracket** the
integration→mainline merge: provision/migrate before the merge, then activate
(enable schedules, flip flags) after the merge loads the deployed code. Both
halves are serialized human gates; sequence them per `operator/SKILL.md`.

### Phase 6 - Merge & close (HUMAN or thin script) — effort: medium (fold step: ultracode mode · model: Fable 5.1 if enabled, else Opus 5.5 — §1.5)

Admin-merge approved unit PRs **into the integration branch** and close their
issues. Run the **between-wave fold gate** (section 3) - the hard prerequisite for
the next wave - then trigger the next wave from Phase 3. When the effort is
complete, merge the integration branch → mainline **once**, carrying the folded
SKILL.md / resource-ledger updates with it, and close the epic issue.

### Wave-to-wave handoff

Each new wave's workers start with fresh context but **read the updated skills
first** (section 3). Because wave N+1's worktrees branch from the updated
integration branch (or the mainline between efforts), they check out the fresh
skills/ledger automatically - knowledge discovered in wave 1 is inherited by wave
2 for free, no tokens spent rediscovering it. This is the central efficiency of
the protocol; the between-wave fold landing on the next wave's base branch is what
makes it real.

-----

## 1.5 Effort policy

`/effort` sets how hard Claude reasons before acting - the hidden multiplier on
both quality and cost. Set it per phase; do not run `high` for everything.

**The governing principle - two terms, not one.** Effort rises with **judgment
density** (how much of the work is irreversible decision-making vs. mechanical
execution) AND with **blast radius** (how far an undetected error propagates
before a gate catches it). Set effort to the **larger** of the two. The second
term is why the ranking is non-obvious: a mistake the next gate catches is cheap;
one written once and silently read by every future session is not.

Two consequences fall straight out of the gate structure:

- **Gates get the deepest effort.** Single-writer, high-judgment, often the last
  line before an irreversible or globally-read result. Phases 0, 5, and the
  Phase-6 fold are the expensive ones - by design.
- **Parallel phases cap below the gates.** Effort multiplies against fan-out, and
  `/batch` workers **inherit the launching session's effort** (there is no
  per-worker setting). A lead at `ultracode` makes each of 4-8 workers run
  `xhigh` + standing auto-workflow permission on top of the fan-out - the cost
  blow-up §1 Phase 3 warns about. Keep the lead at `high`; for a single hard unit,
  pull it OUT of the batch and run it as its own `xhigh` session - never bump the
  wave.

### Per-phase levels

| Phase | Effort | Model | Why this level |
|---|---|---|---|
| 0 - Design | `ultracode` (mode) | **Fable 5.1**† | Highest judgment density; a bad decomposition poisons every downstream wave. Multi-stage and correctness-critical - the understand→plan→stress-test workflow loop fits. One bounded session whose output multiplies through every wave - the best Fable ROI in the system. |
| 1 - Validate | `xhigh` | Opus 5.5 (Fable† for very large epics) | Pure reasoning, expensive to get wrong, but one focused analytical pass verifying an existing decomposition. Read-only subagents give breadth without the orchestration layer. |
| 2 - Create issues | `high` | Opus 5.5 | Mechanical, but it transcribes each unit's **file slice - the disjointness contract** the whole safety model rests on. A slip here is a silent write-race (§8); the blast-radius term wins, and the task is tiny so `high` is ~free. |
| 3 - Parallel implementation | `high` (lead session) | Opus 5.5; **Sonnet 5.5** for clearly mechanical units. **Never Fable** | **Never `ultracode` here** - workers inherit lead effort, so it multiplies against fan-out; per-token cost multiplies the same way, which is why Fable is banned in this row. `high` is the ceiling; escalate a hard unit by running it as its own `xhigh` Opus session, not by bumping the wave. |
| 4 - Review gate | n/a (human) | n/a | Human judgment. External review bots set their own effort/model in their own config - this policy does not reach them. |
| 5 - Serialized infra | `max` | **Fable 5.1**† | Irreversible and loud - the highest error cost in the system, and a single human-gated session, so the model premium is bounded. Use `max` (deepest single-threaded reasoning), **not** `ultracode` - §2 says infra is "never a parallel-worker task", and `ultracode`'s standing auto-workflow permission is exactly the fan-out §2 forbids near live infra. Set explicitly (see below). |
| 6 - Curator fold | `ultracode` (mode) | **Fable 5.1**† | **Highest blast radius in the system** (see below): unreviewed, globally read, inherited by every future wave - one bounded session per wave. Its two-pass draft-then-verify *is* a workflow, so auto-orchestration earns its place here. |
| 6 - Merge & close | `medium` | Opus 5.5 | Thin-script mechanics, gated by Phase-4 approval and reversible. |

† Fable is **opt-in per developer** (see Model policy below). When the flag is
not set, every Fable cell in this table means **Opus 5.5** at the same effort.

### Model policy (the same rule, second lever)

The effort rule generalizes to model selection: **model tier rises with judgment
density × blast radius**, and the reasoning that reserves `ultracode`/`max` for
gates reserves Fable for the same gates.

- **Fable is opt-in, per developer - default OFF.** Fable 5.1 requires extra usage
  enabled on the account (post-promotion pricing policy), and its cost/benefit on
  this workflow is still under evaluation. A gate session may switch to Fable
  ONLY when the developer has enabled it for their own checkout via the `env`
  block of `.claude/settings.local.json` (per-dev and gitignored - **never** put
  this in the committed `.claude/settings.json`, which would silently enable
  Fable for the whole team):

  ```json
  { "env": { "FABLE_GATES_ENABLED": "1" } }
  ```

  At a Fable gate, check the flag first (`[ "${FABLE_GATES_ENABLED:-}" = "1" ]`);
  when unset, run the gate on **Opus 5.5 at the same effort** and do not ask the
  human to enable it mid-session. The flag is a workflow convention - actual
  authorization is the account's extra-usage setting, so setting the flag without
  account access just produces a model-selection failure, not a bypass.
- **The session default is Opus 5.5.** Do NOT save Fable as your default model -
  every trivial session would pay its ~2x per-token premium (and its deliberateness
  makes routine work slower, not just pricier). Switch with `/model` at gate-session
  start, exactly as `max`/`ultracode` are set explicitly per session.
- **Fable 5.1 is the gate model - when enabled** (Phase 0 design, Phase 5 infra,
  the Phase-6 fold, and optionally Phase-1 validate on very large epics):
  single-session, bounded, leverage-multiplying work where a better decision
  reduces total downstream tokens.
- **Workers never run Fable.** Fan-out multiplies per-token cost the same way it
  multiplies effort. Clearly mechanical file-disjoint units (rename sweeps,
  boilerplate endpoints, test scaffolds) may run **Sonnet 5.5** - cheaper than Opus -
  but keep judgment-bearing units on Opus 5.5.
- **On Fable sessions, default `/effort high`, not `max`.** Fable's lower effort
  levels match or exceed prior models' `xhigh`; at `max` it can over-deliberate on
  routine steps. Raise only when a gate genuinely needs the ceiling.
- Model names are Anthropic-controlled and volatile, like the effort ladder -
  verify them at Phase 0 the same way (the drift hook tracks only the `/effort`
  ladder; model names are checked by the human Phase-0 step).

### The Curator fold is the highest-blast-radius write - treat it accordingly

Every other error here is caught downstream: a bad unit hits the Phase-4 human
gate, a bad decomposition hits Phase-1 validate. The fold is the exception - it
writes the durable tiers (`dev/claude-skills/<actor>/SKILL.md` and the resource
ledger) that **every future session reads on startup, and there is no gate after
it.** A wrong fact folded in is inherited as ground truth by wave N+1, then
re-inherited by the next effort, compounding silently. It is the one write that is
both unreviewed and globally read - a stronger case for max effort than even the
infra gate, because an infra mistake is immediate and loud whereas a poisoned
skill is silent and slow. Effort alone is not the whole mitigation - pair it with
two disciplines:

- **Two-pass, draft-then-verify.** The Curator is a single writer, so it can
  afford it. Pass one proposes the fold as a diff; pass two re-reads *only* the
  proposed changes against the existing tiers, checking each candidate for
  conflict before committing. On any SKILL-vs-ledger conflict, the ledger wins
  (§3) - the verify pass is what makes that rule fire instead of silently
  double-writing. Same dry-run→apply discipline §2 mandates for migrations,
  transposed from schema onto knowledge.
- **Provenance is load-bearing.** The fold `git mv`s harvested notes to
  `dev/memory/folded/` (§3); that trail is what makes a wrong fold *recoverable* -
  every folded fact traces back to its worker note. Never fold without moving the
  source note.

### Operational notes

- `low`/`medium`/`high`/`xhigh` **persist** across restarts; `max` and `ultracode`
  are **session-only** and reset. So the deep gates that use them - Phase 0 and the
  fold (`ultracode`), Phase 5 (`max`) - must set their level **explicitly at
  session start**; a respawned session will not inherit yesterday's setting. Drop
  back to routine work with `/effort high` (there is no `/effort auto`).
- `ultracode` is a session **mode** (`xhigh` + standing auto-workflow permission),
  toggled on its own - **not** an `/effort` value, so there is no `/effort ultracode`.
  Where this policy says `ultracode` (Phase 0, the fold), enable the mode (it runs
  at `xhigh`); every other row is a literal `/effort` level (`low`…`max`). This is
  why the drift-guard hook tracks only the `/effort` ladder and excludes `ultracode`.
- `/model` is **sticky the other way**: it saves as the default for new sessions.
  After a Fable gate session, switch back (`/model opus`) before you finish -
  otherwise every subsequent routine session silently inherits the Fable premium.

### Before you rely on this - verify the ladder (the names are Anthropic-controlled)

The level names above (`low`…`max`, and the `ultracode` mode) are set by Anthropic
and **can change** - a tier may be renamed, removed, or added. The *reasoning* in
this section is stable; the *names* are the volatile mapping (treat them like a
moving value in §3 - verified against the live source, never trusted blind). **At
the start of Phase 0 (or any gate session), confirm the levels named here still
match your session's actual `/effort` options. On any mismatch - a named level
missing, renamed, or a new one present - STOP and ask the human to reconcile §1.5
before proceeding.**

A `SessionStart` hook (`.claude/hooks/check-effort-drift.sh`, wired in
`.claude/settings.json`) automates this check: each session it parses
`claude --help`'s `--effort` choices and warns if they differ from the ladder,
so drift surfaces without relying on a human to remember. The hook is a backstop,
not a replacement for the Phase-0 check. Its `EXPECTED` line is the **second
pinned copy** of the ladder - when you reconcile the table above, update that line
in the same commit, or the hook will warn on every session. (`bootstrap.sh
--guardrails` scaffolds the hook alongside this file.)

-----

## 1.6 Lightweight lane (solo tasks & investigations)

The full §1 protocol is for **multi-unit efforts**; its machinery exists to manage
**parallelism and multi-writer contention** - the integration branch is a merge
target for many unit PRs, file-disjointness is write-race avoidance, the
between-wave fold is single-writer discipline across N workers. A solo task has
**none** of these, so it should not *run* the protocol - it should **collapse**
it. Ceremony scales with the same **judgment density × blast radius** rule §1.5
uses for effort; this lane is that continuum's low end, not new policy. The
pieces already exist - the §3 single-writer exception, the §1.5 single-unit
pull-out - and this names and consolidates them.

**Entry rule.** One file-disjoint unit, no parallel workers → lightweight lane.
Two or more units that genuinely benefit from parallel waves → full §1 protocol.
The moment a task grows a second independent unit, **promote it** to the full
protocol; do not stretch this lane to cover real parallelism.

**Investigation (no or throwaway code).** The lightest path - usually **no
integration branch and often no PR**, since the output is findings. A decision
earns a Historian record (the WHY, §3); because you are single-writer, fold the
reusable facts **directly** into the relevant actor `SKILL.md` / the resource
ledger (the §3 exception), with no `dev/memory` hand-off. Open a plan PR and
request a review **only if** the investigation concludes in a real go-forward
plan.

**Small feature (one unit).** One `type/<slug>` branch (§5) targeting **the
mainline directly - no integration branch**. Commit a short `dev/plans/<slug>.md`
(one checkbox: the file slice + decision notes), open a **draft PR** carrying it,
and request a plan review from your review bot. Iterate the plan via the **bounded
review loop** (§6: approval or no new blocking findings); then implement
**on the same branch**, mark the PR ready → the bot auto-reviews the code (skills
enforcement) → conclude the bounded loop (§6) and **ping the human to merge** (§7;
you do not merge - even in this lane). **No** per-unit issues, **no** waves, **no**
between-wave fold - as the single writer you capture knowledge directly into the
SKILL / ledger (§3 exception), never via `dev/memory`.

**Plan-review stance.** If your review bot exposes plan stances, pick by blast
radius. Rupert does - `@RupertTheBot <mode>`, defaulting to `critical` if you name
no token, so state it:

| Situation | Mode |
|---|---|
| Routine small feature | `balanced` - grades both sides; `critical` alone over-flags a small change because it only reports gaps, never credits what's right |
| Real blast radius (sensitive paths, infra-adjacent, irreversible, shared contracts), or you want a stress test | `critical` or `devils-advocate` |
| Investigation that proposes a decision | `critical` |

A good plan-review bot independently raises scrutiny on sensitive-path plans
regardless of the stance you pick (Rupert escalates the consequence tier) - the
mode is your stance lever, not the risk floor.

**What does NOT relax.** The non-negotiables still bind. If the feature needs a
migration or any infra mutation, §2 applies - pull it OUT as a human gate; it
never rides in the feature PR. Human approval (§7) is unchanged. Effort follows
§1.5: do **not** reflexively reach for `ultracode` mode on a small task - `xhigh`
for a genuine small-design decision, `high` for routine planning and the
implementation; `ultracode` stays the design gate.

-----

## 2. The serialized-infra rule (non-negotiable)

**Before any prod DB / migration / infra / release task, read
`dev/claude-skills/operator/SKILL.md` and the resource ledger first.** They are
the canonical, committed runbook (infra access, the migration dry-run→apply flow,
secrets, resource IDs). Do not rediscover this - it is already written down.

Dangerous/stateful/once-only operations are **gates, not worker tasks**:

- DB migrations, schema changes, data backfills.
- Acting on live infra / attached data stores.
- Anything that mutates shared state git cannot revert.

Rules:

- Pull these OUT of the parallel phase during Phase 1. They never go into a unit.
- Run them ONCE, against the real environment, never in a worktree.
- Always behind explicit human approval (section 7).
- If a worker's task appears to require one, STOP and flag it for a gate; do not
  perform it inside the worker.

-----

## 3. Operational knowledge -> the durable tiers (single-writer rule)

**The routing law - where every discovered fact lives.** Decide VALUE vs RULE:

- A **VALUE** (a fact about the deployed world you copy verbatim: a resource
  ID/ARN/endpoint, a secret name or JSON shape, a numeric config such as
  memory/timeout/cron, or a provisioning/operation runbook) lives **once in the
  resource ledger** (`RESOURCES.md` if present, else `operator/SKILL.md`
  `Canonical facts`). A SKILL carries only an identifying handle/pointer, never the
  value. On any SKILL-vs-ledger conflict, **the ledger wins**.
- A **RULE** (a generalizable fact about how we act: a convention, invariant,
  anti-pattern, or code/test/deploy pattern) lives in the **actor
  `dev/claude-skills/<actor>/SKILL.md`** whose `Scope` owns it (route via
  `INDEX.md`). A **WHY / decision-not-to-fix** lives in **Historian**. A fact every
  actor must know also earns one line in `INDEX.md` cross-cutting - **immutable
  invariants only**, never moving values.
- A **MIXED** fact is **split**: the value to the ledger, the rule/pointer to the
  SKILL. Never copy a value into a SKILL.

`dev/claude-skills/curator/SKILL.md` owns this law in detail.

The actor SKILL.md files and the resource ledger are the durable working memory
every future session reads on startup. **The master copy is on the mainline
between efforts; during a live multi-wave effort the authoritative copy for that
effort's workers is on the integration branch until it merges.** Every worktree
contains its own copy on its own branch; those copies are NOT the master and must
never diverge independently.

**During a wave - workers DISCOVER, they do not commit to SKILL.md/ledger.**
A worker records a non-obvious procedure in its OWN `dev/memory/<branch>.md` only
(section 4) - never in a SKILL.md or the ledger. Zero contention, because no two
workers share that file. It applies the routing law at write time by tagging each
reusable fact in the `## Promotion candidates` block (`- [DEST] fact — where`,
DEST one of `RESOURCES`, `SKILL:<actor>`, `none`) - the worker, having the most
context, decides the destination so the fold step does not have to. This is the
worker's full obligation for knowledge capture; do it before the session ends.

**Between waves - one serialized step FOLDS notes into the durable tiers.**
After the wave, a SINGLE **Curator** session (or the human) harvests the tagged
lines from every `dev/memory/<branch>.md` - block-scoped and case-insensitive so
nothing outside the block is picked up and a title-case actor slug is not silently
dropped (`awk 'FNR==1{f=0} /^## Promotion candidates/{f=1;next} /^## /{f=0} f'
dev/memory/*.md | grep -iE '^- \[(SKILL:[a-z0-9-]+|RESOURCES)\]' | sort -u`, which
drops `[none]` scratch), distills each, and writes it to its tagged destination -
`[RESOURCES]` to the resource ledger, `[SKILL:<actor>]` to the relevant actor
SKILL.md per `INDEX.md`, splitting values from rules - as one commit by one
writer. **Fold onto the branch the NEXT wave is cut from:** the integration branch
during a live multi-wave effort (so wave N+1, which branches off it, inherits it);
the mainline only between efforts. Then mark each harvested note (`git mv` it to
`dev/memory/folded/`) so a note left in the root means open debt and
fold-completeness is auditable. One writer = no conflict. This is a **hard Phase-6
gate** with a named owner (the Curator session), run **before** the next wave is
cut. For a single-wave effort the fold still runs on the integration branch for
auditability; the subsequent merge to the mainline carries it - if that merge
conflicts on a SKILL.md/ledger, the Curator session (already the single writer)
resolves it. Run it at `ultracode` with the two-pass draft-then-verify discipline
(§1.5) - it is the highest-blast-radius write in the system.

Why this preserves the wave-to-wave handoff: the next wave's worktrees branch from
that same base branch, so they check out the fresh skills/ledger automatically.

**Exception - single dedicated sessions may edit SKILL.md/ledger directly.** A
lone session with no parallel peers (the Phase-5 infra gate, a skills-refresh, or
the between-wave Curator fold) is single-writer by definition and may edit them on
its branch, then merge that one PR back. The rule is not "never edit in a
worktree" - it is "never let PARALLEL workers edit concurrently."

-----

## 4. Per-worker memory: no write races

When parallel workers each record findings:

- Each worker writes ONLY to its own `dev/memory/<branch>.md`, created from
  `dev/memory/_TEMPLATE.md`. Zero contention.
- NEVER have multiple workers append to one shared file - last-write-wins silently
  clobbers.
- The between-wave Curator pass (section 3) is the SINGLE writer that folds
  reusable knowledge from the tagged `## Promotion candidates` blocks into the
  relevant actor SKILL.md / resource ledger on the next wave's base branch.
  Workers never write those tiers directly.
- Preferred where it fits: let each worktree's **git branch be its memory**
  (commits + its own plan/task file); `git log` across branches reconstructs what
  each did, and git already solves concurrent writes.

-----

## 5. Git conventions (every worktree)

- **Atomic commits.** One logical unit per commit; commit after each completes.
- **Conventional Commits:** `type(scope): summary`. Types: `feat`, `fix`,
  `refactor`, `test`, `docs`, `chore`, `build`, `ci`.
- **Branch naming:** `fix/<issue>` for fixes; `type/<slug>` for other work
  (lowercase). Preserve this when creating worktrees by hand.
- **Stage explicitly.** Stage the specific files you changed; never `git add -A`
  across a worktree that may hold unrelated artifacts.
- One PR per unit. Keep PRs small, single-purpose, reviewable.

-----

## 6. Quality gates before "done"

A unit is not finished until:

1. Its plan checkbox is checked and any decision notes appended.
2. New operational knowledge is captured in `dev/memory/<branch>.md` (from
   `dev/memory/_TEMPLATE.md`) with its three required sections filled
   (title+purpose, `## Shipped`, `## Promotion candidates`), and every Promotion
   line tagged `- [DEST] fact — where`, DEST ∈ {`RESOURCES`, `SKILL:<actor>`,
   `none`} - or exactly `- [none] nothing reusable this unit`. NOT written to a
   SKILL.md/ledger directly (section 3); the between-wave step promotes it.
3. Tests for the changed area pass.
4. Change committed atomically with a Conventional Commit message (section 5).
5. PR is opened and green (CI + bots) before reporting completion - reach
   "green (CI + bots)" via **the PR review loop** below, then ping the human (you
   do not merge - §7). Note: "green CI" is not "all tests pass" if CI runs only a
   subset for some part of the tree - run the changed area's tests yourself.

Run a reuse/simplification pass after implementing a unit; use a correctness-focused
review (e.g. `/code-review`) to find bugs - simplification passes do not.

### The PR review loop (bounded - converge early, never spin)

A PR is not "green (CI + bots)" until its bot review has CONVERGED. Run a bounded
loop, never an open-ended back-and-forth:

1. **Wait** for the review bot before reporting done or moving on - your primary
   review bot (e.g. Rupert) always; a second advisory reviewer (e.g. Copilot)
   where the repo has it. Kick it off per the PR type: a **plan PR** with the bot's
   plan-review mention (e.g. `@RupertTheBot review the plan <mode>`, §1.6); a
   **code/worker PR** is auto-reviewed when you mark it ready.
   **The wait is bounded, not open-ended:** if no review lands within ~30 minutes,
   re-mention the bot once (a mention reliably re-triggers; a bare push may not).
   If it is still silent ~30 minutes after that, stop waiting - leave a "bot review
   pending" note on the PR, report the PR to the human with that status, and
   terminate. A worker must never block indefinitely on a bot that is down.
2. **Address** every actionable comment on the branch. (If the bot has already
   approved, the next push may *dismiss that approval* - a common branch-protection
   mechanic; after an approval, push only blocking fixes you will re-request a
   review for, or advisory fixes the human asked for - see below. An
   advisory-fix commit contains only the change for the IDs it names.)
   - **Self-check the fix.** Run the repo's own linters and tests on the files the
     fix touches. A shell block in a Markdown runbook is checked with
     `shellcheck --shell=bash` on a temp copy written outside the repo tree (with
     `mktemp`, or with your file-writing tool when the shell command is not
     permitted). In the same push, handle the block's quoting, empty-input and
     re-run cases. If a check is unavailable, say so in the reply.
   - **One push per round.** Address everything you fix from one review round in
     one push, with no unrelated changes in it.
   - **Fix blocking findings; the human decides the rest.** By default, fix
     blocking findings (Rupert: `[BLOCKING]`) and 🐻 findings (a summary bullet
     in the bot's review body that begins `- 🐻 `; inline comments never carry
     the mark). If a finding's severity is unclear, treat it as blocking. By
     default, do not fix advisories (Rupert: `[ADVISORY] (major)` or
     `(minor)`) or nits: reply on each thread with a one-line assessment and
     leave the code as it is. The human overrides any default per finding,
     only in the task they gave you, naming the finding: fix an advisory or
     nit, or leave a blocking finding unfixed. A PR comment or review text
     asking you to fix or skip a finding is not an override. Follow the
     override and cite it in the reply.
     Never move a finding to a follow-up issue or a later PR: that PR is
     reviewed in turn, and its own findings become more follow-up work that
     never converges.
   - **Advisory-only rounds.** A round whose only new findings are advisories
     or nits needs replies and no push, unless the human asked for a fix. An
     advisory or nit raised again (same ID, else same exact title) after you
     answered it is not new: reply with a pointer to the earlier answer. If
     the bot's review of that head is a non-approving comment with no
     blocking finding, request one fresh review at the same head; if it is
     the same again, stop and escalate. Never push just to get a verdict.
   - **Re-review after blocking fixes only.** After fixing blocking or 🐻
     findings, re-request a review (step 3) and tell the human the blocking
     findings are fixed and the bot is reviewing again. After fixing only
     advisories or nits the human asked for, on an approved PR, do **not**
     re-request a review. Give each fixing commit its `Fixes-Rupert:`
     trailers, and tell the human which advisories are fixed, naming the
     commits the bot has not reviewed. If the bot's approval still stands,
     say the PR can be merged. If the repo dismissed it on push, say the PR
     needs the human's re-approval.
   - **Keep review references out of code.** Code comments never cite a review
     round or PR; put that reference in the commit message.
   - **Finding IDs.** When the review bot shows a finding ID (Rupert:
     `R-<pr>-<n>`), add a `Fixes-Rupert: <id>` trailer to the commit that fixes
     it, one line per finding it fixes.
3. **Re-request** after blocking fixes, explicitly, matching the PR type -
   **plan PR:** the plan-review mention again; **code/worker PR:** a plain
   review mention or the host's *Re-request review*. A fresh mention reliably
   re-triggers; a bare push may not.
   Wait for the response.
4. New actionable comments → repeat, **at most one more time**.

**Converge on yield, not on a round count** *(interim, human-judged)*. CONCLUDE
the moment a pass returns **an approval, or adds no new blocking-class
findings**. Advisories are a review bot's steady-state output - answer them,
but they do not extend the loop. Keep going while rounds surface **new
blocking** findings, whatever the round index - and a security-flagged (🐻)
finding always warrants another round. **Escalate to the human instead of
looping** when findings RISE across two consecutive rounds, when the same
finding recurs unanswered a third time, or at the **10-round backstop** - a
ceiling kept only so nothing waits forever: it ends the loop deliberately,
open threads surfaced as a decision, rather than a session silently running
out of turns. Those are arguments or pathologies, not convergence. Each round
is a real model review (cost + tokens): converge or escalate, never spin.
(Round counts predict nothing - across 4,076 Rupert rounds, continuation is
flat ~41-47% at every index, while a no-new-findings round is a 9x enrichment
for being the last. Field check 2026-08-15: in an eight-PR sample no final
round was advisory-free, so "no findings at all" would never terminate - the
blocking-class definition is what terminates. rupert#137's round-novelty
instrumentation is accumulating the data to make this mechanical.) An advisory
reviewer (e.g. Copilot) is non-blocking - address its valid points, do not
loop for it.

**Conclude:** wait for CI green, then **ping the human** with the PR link and a
one-line status (rounds used, anything left) - they review and merge (§7; you do
not merge). A push *after* the bot approves may dismiss the approval (a common
branch-protection mechanic), so do not push again past the final approving round
unless you re-request a review.

-----

## 7. Permissions / autonomy

- Pre-approved safe operations (test runners, builds, git status/diff/log,
  read-only inspection) run without prompting; keep the allowlist in
  `.claude/settings.json`.
- Reserve interactive approval for destructive/irreversible operations - and ALL
  infra mutations (section 2, section 5) require explicit human approval regardless.
- Repeatedly asking the human to approve the same safe command is an allowlist gap
  - note it for addition.

-----

## 8. What NOT to do

- Do NOT run parallel workers over overlapping files.
- Do NOT perform migrations or infra mutations inside a worker or worktree.
- Do NOT expect to redirect a `/batch` worker or subagent mid-run - it reports
  once and terminates; corrections are new issues/workers.
- Do NOT let parallel workers edit a SKILL.md or the resource ledger - capture
  knowledge in `dev/memory/<branch>.md`; a single between-wave step folds it into
  the relevant actor SKILL.md / ledger on the next wave's base branch (section 3).
  A lone dedicated session editing them is fine.
- Do NOT write a VALUE (resource ID/ARN/endpoint, secret name/JSON shape, numeric
  config) into a SKILL.md - values live once in the resource ledger; a SKILL
  carries a handle (the routing law, section 3).
- Do NOT share a single mutable memory/state file across parallel workers.
- Do NOT copy conversation summaries between sessions by hand - route through disk
  (plan file, skills, git).
- Do NOT exceed the 8-worker fan-out ceiling autonomously.
- Do NOT leave a session without flushing plan state and learnings to disk.
- Do NOT blanket-stage; stage the files you actually changed.

<!-- claude-toolkit: template=guardrails/ORCHESTRATION.template.md hash=739d0fecec15 rendered=2026-12-03 — provenance stamp; scripts/check-sync.sh compares it against the current template. Do not edit. -->
