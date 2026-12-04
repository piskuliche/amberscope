# SKILLS_CONTEXT.md — amberscope

*Tiny per-repo input for claude-toolkit's `skills/GENERATE_SKILLS.md` (a toolkit file, not one in this repo; `generate.sh` reads both). Keep this short.*

*A placeholder is the `<…>` text before a "(fill in for this repo)" marker; other `<…>` text, such as `<prefix>-<actor>`, is not one. Replace each placeholder AND its marker with this repo's value: a marker left behind is read as part of the value. In a section that says Optional, delete both when nothing applies. If you can't fill a field confidently, leave it blank — Claude will detect or flag it in Gaps.*

## Identity

- **Repo name:** <e.g., `orbit`, `llama`> (fill in for this repo)
- **Skill prefix:** <e.g., `orbit`, `llama`> (fill in for this repo) — used as `<prefix>-<actor>` in frontmatter `name:`. Must be unique across all ATTMOS repos.
- **Primary owner (GitHub handle):** <e.g., `Madu86`> (fill in for this repo) — used as default `Owner:` in skill footers.
- **GitHub org/repo:** <e.g., `ATTMOS/orbit`> (fill in for this repo)

## One-line description

What this repo *is*, in one sentence. Example: `"Orbit is ATTMOS's internal business management platform running on serverless AWS (Lambda, DynamoDB, S3, API Gateway v2, Cognito, CloudFront)."`

<your one-liner here> (fill in for this repo)

## Known constraints Claude would otherwise miss

Things a human knows that Claude would either take a long research pass to discover or would plausibly get wrong. Examples of the kind of thing to put here:

- "This repo extends an existing platform; don't propose rewrites."
- "We're mid-migration from X to Y — both exist, Y is the target."
- "The `legacy/` directory is frozen; don't modify it."
- "The project uses non-obvious conventions for reason Z."
- Relevant infra identifiers from memory (AWS account, region, VPC, etc.) if they'd otherwise need discovery.

Keep to 3–8 bullets. If you have more, most of them probably belong in the skill files, not here.

<your bullets here> (fill in for this repo)

## Pointers that save a research pass

Optional. Specific paths or files Claude should read first if you already know they're load-bearing. Examples:

- Main entry point: `<path>` (fill in for this repo)
- Core config loader: `<path>` (fill in for this repo)
- The one module every other module imports: `<path>` (fill in for this repo)

<your pointers here> (fill in for this repo)

## Explicit non-goals for the skills

Optional. Things Claude should *not* try to document this round, with reasons. Examples:

- "Skip Historian — repo is <3 months old, no history worth capturing yet."
- "Skip Integrator — no external integrations yet."

If an actor is genuinely not applicable, it's better to have a 10-line skill that says so than to force content.

<your non-goals here> (fill in for this repo)

---

*Once this file is filled in, generate the skills with the toolkit's `scripts/generate.sh`, as the toolkit README's "Generating skill files" section describes.*
