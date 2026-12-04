#!/usr/bin/env node
// Memory-capture CI gate — fails a code-bearing PR that lacks
// dev/memory/<branch>.md or whose Promotion-candidates block is empty/malformed;
// and an infra diff that neither updates a resource ledger nor carries a
// [RESOURCES] line. The capture/fold protocol lives in
// dev/claude-skills/curator/SKILL.md (and ORCHESTRATION.md §4/§6 where present).
//
// Shipped by claude-toolkit bootstrap.sh (canonical copy:
// guardrails/ci/check-memory-capture.mjs; first proven on orbit). Three
// per-repo tunables below: EXEMPT (what never counts as code), INFRA (which
// paths count as infrastructure), and LEDGERS (the resource-ledger files).
//
// Known, deliberate limitations:
//   - The exemption is coarse ON PURPOSE: everything under dev/ (the invariant
//     is that dev/ holds knowledge artifacts, never runtime code) and every
//     *.md/docs file is exempt. If this repo ever puts build-driving files
//     under dev/ or docs/, tighten EXEMPT.
//   - The workflow runs the BASE branch's copy of this script, so a PR cannot
//     edit the gate that judges it. That is not a trust boundary: the workflow
//     file itself comes from the PR, so a same-repo author can still change
//     what runs. Human review is the backstop for adversarial changes — the
//     gate defends against FORGETTING, not malice.
//   - Branch→note mapping is lossy (lowercased, "/"→"-"): Feature/My-Work and
//     feature/my-work map to the same dev/memory/feature-my-work.md. Note
//     filenames must use the normalized (lowercase, dashed) branch name.
import { execFileSync } from "node:child_process";
import { existsSync, readFileSync } from "node:fs";

// TUNABLE: the actors a "- [SKILL:<actor>]" promotion line may name — the
// generated set plus any actor this repo adds (dev/claude-skills/<actor>/;
// lowercase letters, digits and dashes, e.g. "library-engineer").
const ACTORS = ["architect","historian","inspector","integrator","librarian","operator","techlead","user","curator"];
// TUNABLE: paths that never count as code (docs/plan/skill/note-only PRs are
// exempt — the fold PR, plan PRs, skill updates, published docs).
const EXEMPT = [/^dev\//, /^docs\//, /\.md$/];
// TUNABLE: paths whose change means "this PR touches infrastructure" — such a
// diff must update the ledger or tag a [RESOURCES] promotion line. Defaults
// suit ATTMOS serverless/AWS repos; adjust to this repo's layout.
const INFRA = [/migrations\//, /migrate\.mjs$/, /provision-/, /\.github\/workflows\/.*(deploy|-to-s3|publish|release|build-image)/, /^infra\//, /terraform|cloudformation/i, /eventbridge|iam|sqs|secretsmanager/i];
// TUNABLE: the resource ledgers. An infra diff passes when it changes any of
// them: RESOURCES.md, or the operator skill where a repo keeps its VALUEs
// there instead. A repo whose ledger is RESOURCES.md may drop the second
// entry, so an operator-skill edit alone no longer satisfies the check. A
// "- [RESOURCES] …" promotion line always satisfies the infra check too (the
// fold routes it).
const LEDGERS = ["RESOURCES.md", "dev/claude-skills/operator/SKILL.md"];

// A Dependabot bump carries no worker lessons and a bot cannot write a note,
// so its PR reports SKIP instead of sitting red forever (pm#1044). Keyed on
// the numeric GitHub user id of dependabot[bot] for both the PR author
// (pull_request.user.id) AND the event actor (actor_id) — never a login
// string or the branch name (anyone can push a dependabot/… branch); a human
// push onto a bot PR is still gated.
// Env contract with memory-capture.yml: BASE_REF, BASE_SHA, HEAD_REF,
// PR_AUTHOR_ID and PR_ACTOR_ID. The login variables PR_AUTHOR and PR_ACTOR,
// which earlier workflows set, are ignored: under such a workflow a bot PR
// is gated like any other (fail closed), until the workflow is re-synced.
const BOT_ID = "49699333";   // dependabot[bot]
if (process.env.PR_AUTHOR_ID === BOT_ID && process.env.PR_ACTOR_ID === BOT_ID) {
  console.log("memory-capture: SKIP (dependabot[bot] PR, no lessons to capture)");
  process.exit(0);
}

const BASE = process.env.BASE_REF || "origin/main";
// argv form (execFileSync) everywhere — no shell, so an odd/hostile ref name in
// BASE_REF/HEAD_REF cannot inject a command; git just rejects a bad revision.
const BRANCH = process.env.HEAD_REF || execFileSync("git", ["rev-parse", "--abbrev-ref", "HEAD"]).toString().trim();

// Compute the diff, degrading through BASE_SHA (the workflow passes the PR
// base commit) so an unfetched origin/<base> ref fails with an actionable
// message instead of a raw stack trace. Fail-CLOSED: a gate that cannot see
// the diff cannot certify the PR.
function diffAgainst(ref) {
  return execFileSync("git", ["diff", "--name-only", `${ref}...HEAD`]).toString().split("\n").filter(Boolean);
}
let changed;
try {
  changed = diffAgainst(BASE);
} catch {
  const sha = process.env.BASE_SHA;
  try {
    if (!sha) throw new Error("no BASE_SHA");
    changed = diffAgainst(sha);
  } catch {
    console.error(`memory-capture: FAIL — could not compute diff against "${BASE}"${sha ? ` or base SHA ${sha}` : ""}. ` +
      `Is the base branch fetched? (actions/checkout needs fetch-depth: 0.)`);
    process.exit(1);
  }
}

const codeChanged = changed.some(f => !EXEMPT.some(re => re.test(f)));
if (!codeChanged) { console.log("memory-capture: docs/plan/skill-only PR — exempt"); process.exit(0); }

const fail = m => { console.error(`memory-capture: FAIL — ${m}`); process.exit(1); };
const mem = `dev/memory/${BRANCH.toLowerCase().replace(/\//g, "-")}.md`;
if (!existsSync(mem)) fail(`missing ${mem} (copy dev/memory/_TEMPLATE.md). Format: dev/claude-skills/curator/SKILL.md.`);

const body = readFileSync(mem, "utf8");
if (!/^##\s+Promotion candidates/m.test(body)) fail(`${mem}: no "## Promotion candidates" block.`);
// Scope to the Promotion-candidates block only (matches the documented harvest).
const block = (body.split(/^##\s+Promotion candidates.*$/m)[1] || "").split(/^##\s+/m)[0];
const lines = block.split("\n").filter(l => /^-\s+\[[^\]]+\]/.test(l));
if (!lines.length) fail(`${mem}: Promotion candidates has no "- [DEST] …" line (use "- [none] …").`);
for (const l of lines) {
  const m = l.match(/^-\s+\[(SKILL:([a-zA-Z0-9-]+)|RESOURCES|none)\]/i);
  if (!m) fail(`bad Promotion line: ${l.trim()}`);
  if (m[2] && !ACTORS.includes(m[2].toLowerCase())) fail(`unknown actor "${m[2]}" in: ${l.trim()}`);
}

// Case-insensitive to match the promotion-line validation above and the
// documented case-insensitive fold harvest.
if (changed.some(f => INFRA.some(re => re.test(f))) &&
    !LEDGERS.some(l => changed.includes(l)) &&
    !lines.some(l => /^-\s+\[RESOURCES\]/i.test(l)))
  fail(`infra diff but no update to ${LEDGERS.join(" or ")} and no "- [RESOURCES] …" line (see curator/SKILL.md).`);

console.log(`memory-capture: OK (${mem}, ${lines.length} line(s))`);
