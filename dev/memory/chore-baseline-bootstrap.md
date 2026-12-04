<!--
  dev/memory/_TEMPLATE.md — copy this to dev/memory/<branch>.md at session start.
  <branch> is your branch name (lowercase) with slashes turned to dashes — the
  slug must be UNIQUE within the repo (it is your write-race-free filename):
      feat/notif-unit2-api  ->  dev/memory/feat-notif-unit2-api.md
    branch=$(git rev-parse --abbrev-ref HEAD | tr '[:upper:]' '[:lower:]' | tr '/' '-')

  Only three sections are REQUIRED — Title+purpose, ## Shipped, and
  ## Promotion candidates — so a thin unit fills this in under two minutes.
  Everything else is omit-if-empty. See dev/claude-skills/curator/SKILL.md
  (and ORCHESTRATION.md, if this repo runs the phased wave workflow) for the why.
-->
# Adopt the ATTMOS repo baseline

<one sentence: what this unit does + its file-disjoint slice>

## Shipped            <!-- REQUIRED. PR-description material; the disjoint slice. NOT promoted. -->
- ADD  `path` — what it does
- EDIT `path` — what changed
- test `path` (N tests)

## Gotchas & decisions   <!-- optional; omit if none. Tag inline so review is grep-able: -->
<!-- (REVIEWER: verify against unit N)  (DEFERRED: follow-up, not done here)  (OUT-OF-SCOPE: belongs to unit N) -->
-

## Operator / infra gate   <!-- optional; ONLY if work needs a serialized-infra step (migration / deploy / live data). -->
<!-- Name the must-run-once step and state it is NOT done here. See operator/SKILL.md and the resource ledger. -->
-

## Validation            <!-- optional; one line. e.g. "31 tests pass" or "CI typechecks only". -->
-

## Promotion candidates   <!-- REQUIRED. The ONLY machine-folded block: the between-wave Curator step harvests THIS block only. -->
<!-- One line per reusable fact, STRICT grammar (a fold script greps it):
       - [DEST] <one-line reusable fact> — <where it bites / how to apply>
     DEST is exactly one of:
       RESOURCES        a VALUE -> the repo's resource ledger
                        (resource ID/ARN/endpoint, secret name/JSON shape,
                         numeric config like memory/timeout/cron, a provisioning/operation runbook)
       SKILL:<actor>    a RULE  -> dev/claude-skills/<actor>/SKILL.md
                        (convention | invariant | anti-pattern | code/test/deploy pattern)
                        <actor> is the LOWERCASE directory name (not INDEX.md's title-case label):
                        architect historian inspector integrator librarian operator techlead user curator
                        (a WHY / decision-not-to-fix => SKILL:historian)
       none             one-off scratch; the fold step SKIPS it
     Rules:
       - Split a MIXED fact into TWO lines: the VALUE -> [RESOURCES], the RULE/POINTER -> [SKILL:<actor>].
         Never copy a value into a SKILL — a SKILL carries a handle (a name), not the value.
       - If you re-derived something you EXPECTED to already be in a SKILL, tag it anyway and
         append ' (RE-DERIVED — was missing)' — the per-wave count of these is the fold-health metric.
       - If nothing is reusable, write exactly:  - [none] nothing reusable this unit
     Fold harvest (single between-wave Curator writer, from repo root) — scoped to THIS block only,
     case-insensitive so a title-case actor slug is not silently dropped:
       awk 'FNR==1{f=0} /^## Promotion candidates/{f=1;next} /^## /{f=0} f' dev/memory/*.md \
         | grep -iE '^- \[(SKILL:[a-z0-9-]+|RESOURCES)\]' | sort -u
-->
- [none] nothing reusable this unit

## Out of scope (other units) — did NOT implement   <!-- optional; non-goals -->
-

## Baseline adoption

Toolkit: claude-toolkit ad597d7e8b0d05007ec6e6d42ad4b795f54a470c (profile code).

Written:
- `dev/claude-skills/sync-claude-skills.sh`
- `dev/claude-skills/SKILLS_CONTEXT.md`
- `dev/claude-skills/README.md`
- `dev/claude-skills/curator/SKILL.md`
- `dev/claude-skills/curator/references/capture-and-fold.md`
- `dev/claude-skills/curator/references/tree-mode.md`
- `dev/memory/_TEMPLATE.md`
- `dev/memory/folded/.gitkeep`
- `dev/plans/.gitkeep`
- `scripts/check-memory-capture.mjs`
- `.github/workflows/memory-capture.yml`
- `CLAUDE.md`
- `ORCHESTRATION.md`
- `GLOSSARY.md`
- `decisions/README.md`
- `decisions/_template.md`
- `footguns/README.md`
- `footguns/_template.md`
- `footguns/platform.md`
- `.claude/hooks/check-effort-drift.sh`
- `.claude/hooks/check-memory-index.sh`
- `.claude/hooks/session-hook.sh`
- `.claude/hooks/reprime-register.sh`
- `.claude/hooks/fold-wall.sh`
- `.claude/hooks/publish-guard.sh`
- `.claude/settings.json`

Skipped:
