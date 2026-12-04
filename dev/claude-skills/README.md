# dev/claude-skills/

This directory is amberscope's institutional memory for Claude Code. Each subdirectory is an "actor" — a perspective on the codebase (architect, techlead, operator, etc.) — with its own `SKILL.md` describing what someone in that role needs to know.

## For new contributors

After cloning, run the sync script once:

```bash
chmod +x ./dev/claude-skills/sync-claude-skills.sh
./dev/claude-skills/sync-claude-skills.sh
```

This symlinks each actor skill into `~/.claude/skills/amberscope-<actor>/` so Claude Code auto-discovers these skills in any session (Claude Code only discovers skills exactly one level deep, so each actor needs its own link). You only need to do this once per machine per repo.

Check status any time: `./dev/claude-skills/sync-claude-skills.sh --status`

## What's here

- `INDEX.md` — Claude-facing index of all actors and when to consult each.
  Optional: `generate.sh` writes it with the actor skills, so a repo that has
  not generated its skills has no `INDEX.md`. When it is absent, list the
  actor directories instead (`ls dev/claude-skills/`).
- `<actor>/SKILL.md` — one per actor, dense and Claude-readable
- `curator/SKILL.md` — the standard knowledge-capture skill (VALUE vs RULE routing
  law + the between-wave fold). Shipped by claude-toolkit, the same across repos;
  edit only to change the protocol itself. Optional: not every repo has
  `curator/`; when it is absent, record findings in the worker note below and
  fold them into the actor skills by hand.
- `SKILLS_CONTEXT.md` — repo-specific input used during skill generation
- `sync-claude-skills.sh` — symlink script (run once after cloning)

Workers capture in-flight findings in `../memory/<branch>.md` (from
`../memory/_TEMPLATE.md`); the between-wave fold promotes the tagged
`## Promotion candidates` lines into the actor skills / resource ledger. See
`curator/SKILL.md` when it exists. `ORCHESTRATION.md` (repo root) is optional:
only a repo that runs the multi-agent wave workflow has it; without it, skip
the wave steps and work one PR at a time.

The actor list and what each covers is in [INDEX.md](INDEX.md) when the repo
has one (see above).

## Maintenance

These files are *living documentation*. The cardinal rule:

> **PRs that change anything a skill describes must update that skill in the same PR.**

If you change architecture, add a convention, deprecate a pattern, or change deploy/CI behavior, the relevant skill file updates in the same PR. Reviewers will block PRs that don't.

Each skill has an owner listed in its footer. Owners re-read quarterly and update the `Last reviewed:` timestamp.

## Rupert review

PRs in this repo can be reviewed by Rupert (assign Rupert's GitHub account as a reviewer). Rupert reads these skills and flags deviations between the diff and the documented conventions. Two ways to resolve a Rupert comment:

1. Update the code to match the skill.
2. Update the skill if the new behavior is intentional and the convention is changing.

Either is fine. What's not fine is ignoring Rupert and merging — that's how the skills get out of sync with reality.

## Generating / regenerating

The skills were initially generated using `claude-toolkit`. To regenerate:

```bash
cd ~/Work/claude-toolkit
./scripts/generate.sh ~/Work/amberscope --output-dir /tmp/skills-staging
diff -r ./dev/claude-skills/ /tmp/skills-staging/
# review and merge selectively
```

Day-to-day, prefer hand-editing skills in the PR that motivates the change.

<!-- claude-toolkit: template=skills/README.template.md hash=ae16398e332e rendered=2026-12-03 — provenance stamp; scripts/check-sync.sh compares it against the current template. Do not edit. -->
