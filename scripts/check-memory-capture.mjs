#!/usr/bin/env node
// Memory-capture CI gate — fails a code-bearing PR that lacks
// dev/memory/<branch>.md or whose Promotion-candidates block is empty/malformed;
// and an infra diff that neither updates a resource ledger nor carries a
// [RESOURCES] line. The capture/fold protocol lives in
// dev/claude-skills/curator/SKILL.md (and ORCHESTRATION.md §4/§6 where present).
//
// Canonical copy: claude-toolkit guardrails/ci/check-memory-capture.mjs (first
// proven on orbit). scripts/gen-memory-capture-gate.sh embeds it in the shared
// workflow .github/workflows/memory-capture-gate.yml, and each ATTMOS repo's
// caller runs that workflow at claude-toolkit's release/v1 (claude-toolkit's
// own caller runs the PR head's copy). The scripts/check-memory-capture.mjs
// that bootstrap installs in a repo is not run: editing it tunes nothing.
//
// Per-repo tunables live in .github/memory-capture.json on the PR's BASE
// branch, read with `git show <base>:.github/memory-capture.json`. The PR
// head's copy is never read, so a PR cannot loosen its own check. Schema 1:
//   {"schema": 1, "infra": [<regex>...], "ledgers": [<path>...], "exempt": [<regex>...]}
// infra: paths that count as infrastructure; ledgers: the resource-ledger
// files; exempt: paths that never count as code. A key that is present
// replaces that DEFAULT_* list below; an absent key keeps it. A bad file
// fails the gate (fail closed). Full rules: guardrails/README.md.
//
// Known, deliberate limitations:
//   - The default exemption is coarse ON PURPOSE: everything under dev/ (the
//     invariant is that dev/ holds knowledge artifacts, never runtime code)
//     and every *.md/docs file is exempt. A repo that puts build-driving files
//     under dev/ or docs/ narrows "exempt" in its .github/memory-capture.json.
//   - An integrity improvement, not a trust boundary. Under pull_request the
//     caller workflow runs from the PR head, so a same-repo PR can retarget
//     the call or delete the caller. The gate script comes from release/v1 and
//     the tunables from the base branch, so an accidental or one-file edit
//     cannot weaken the check; human review is the backstop for adversarial
//     changes — the gate defends against FORGETTING, not malice.
//   - Branch→note mapping is lossy (lowercased, "/"→"-"): Feature/My-Work and
//     feature/my-work map to the same dev/memory/feature-my-work.md. Note
//     filenames must use the normalized (lowercase, dashed) branch name.
import { execFileSync } from "node:child_process";
import { existsSync, readFileSync } from "node:fs";

// The actors a "- [SKILL:<actor>]" promotion line may name: the generated set
// (lowercase letters, digits and dashes). Not a per-repo tunable:
// .github/memory-capture.json does not change it.
const ACTORS = ["architect","historian","inspector","integrator","librarian","operator","techlead","user","curator"];
// DEFAULT exempt: paths that never count as code (docs/plan/skill/note-only
// PRs are exempt — the fold PR, plan PRs, skill updates, published docs).
const DEFAULT_EXEMPT = [/^dev\//, /^docs\//, /\.md$/];
// DEFAULT infra: paths whose change means "this PR touches infrastructure" —
// such a diff must update a ledger or tag a [RESOURCES] promotion line. The
// defaults suit ATTMOS serverless/AWS repos.
const DEFAULT_INFRA = [/migrations\//, /migrate\.mjs$/, /provision-/, /\.github\/workflows\/.*(deploy|-to-s3|publish|release|build-image)/, /^infra\//, /terraform|cloudformation/i, /eventbridge|iam|sqs|secretsmanager/i];
// DEFAULT ledgers: an infra diff passes when it changes any of them:
// RESOURCES.md, or the operator skill where a repo keeps its VALUEs there
// instead. A repo whose ledger is RESOURCES.md may list only that, so an
// operator-skill edit alone no longer satisfies the check. A "- [RESOURCES] …"
// promotion line always satisfies the infra check too (the fold routes it).
const DEFAULT_LEDGERS = ["RESOURCES.md", "dev/claude-skills/operator/SKILL.md"];

// The per-repo config file and its bounds. A config regex source is compiled
// with `new RegExp(source)`, no flags, and is matched only against the PR's
// changed paths. The caps limit the config's size, not worst-case matching
// time: a source such as `(a+)+$` can still backtrack catastrophically, and
// the gate job's timeout-minutes is the backstop. A ledger entry is an exact
// repo-relative path as `git diff --name-only` prints it, so one that could
// never match (a leading "/" or "./", a "\", a ".." segment) fails closed.
const CONFIG_PATH = ".github/memory-capture.json";
const CONFIG_LISTS = ["infra", "ledgers", "exempt"];
const CONFIG_REGEX_LISTS = ["infra", "exempt"];
const MAX_ENTRIES = 200;     // per list
const MAX_REGEX_CHARS = 300; // per regex source
const NOT_REPO_PATH = /^\.?\/|\\|(^|\/)\.\.(\/|$)/;
const has = (o, k) => Object.prototype.hasOwnProperty.call(o, k);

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
// baseRef: the ref the diff was taken against; the config is read from it too.
let changed, baseRef = BASE;
try {
  changed = diffAgainst(BASE);
} catch {
  const sha = process.env.BASE_SHA;
  try {
    if (!sha) throw new Error("no BASE_SHA");
    changed = diffAgainst(sha);
    baseRef = sha;
  } catch {
    console.error(`memory-capture: FAIL — could not compute diff against "${BASE}"${sha ? ` or base SHA ${sha}` : ""}. ` +
      `Is the base branch fetched? (actions/checkout needs fetch-depth: 0.)`);
    process.exit(1);
  }
}

// loadConfig(ref) — the lists set in CONFIG_PATH on the base ref, as
// { infra?: RegExp[], ledgers?: string[], exempt?: RegExp[] }; {} when the
// file is absent. Never reads the working tree (the PR head). Any problem
// with the file fails the gate, naming it: fail CLOSED.
function loadConfig(ref) {
  const bad = m => {
    console.error(`memory-capture: FAIL — ${CONFIG_PATH} on the base branch (${ref}): ${m}`);
    process.exit(1);
  };
  let entry;
  try {
    entry = execFileSync("git", ["ls-tree", "--full-tree", ref, "--", CONFIG_PATH]).toString();
  } catch { bad("git ls-tree could not look it up"); }
  if (!entry.trim()) return {};
  if (!/^100(644|755) blob /.test(entry)) bad("it is not a regular file");
  let text;
  try {
    text = execFileSync("git", ["show", `${ref}:${CONFIG_PATH}`]).toString();
  } catch { bad("git show could not read it"); }
  let cfg;
  try { cfg = JSON.parse(text); } catch (e) { bad(`not valid JSON (${e.message})`); }
  if (cfg === null || typeof cfg !== "object" || Array.isArray(cfg)) bad("the top level is not a JSON object");
  if (cfg.schema !== 1) bad(`unknown "schema" ${JSON.stringify(cfg.schema) ?? "(missing)"}; this gate reads schema 1`);
  for (const k of Object.keys(cfg))
    if (k !== "schema" && !CONFIG_LISTS.includes(k)) bad(`unknown key "${k}" (known: schema, ${CONFIG_LISTS.join(", ")})`);
  const out = {};
  for (const k of CONFIG_LISTS) {
    if (!has(cfg, k)) continue;
    const list = cfg[k];
    if (!Array.isArray(list)) bad(`"${k}" is not a list`);
    if (list.length > MAX_ENTRIES) bad(`"${k}" has ${list.length} entries; the limit is ${MAX_ENTRIES}`);
    list.forEach((s, i) => {
      if (typeof s !== "string" || s === "") bad(`"${k}"[${i}] is not a non-empty string`);
    });
    if (!CONFIG_REGEX_LISTS.includes(k)) {
      list.forEach((s, i) => {
        if (NOT_REPO_PATH.test(s)) bad(`"${k}"[${i}] ${JSON.stringify(s)} is not a repo-relative path (no leading "/" or "./", no "\\", no ".." segment)`);
      });
      out[k] = list;
      continue;
    }
    out[k] = list.map((s, i) => {
      if (s.length > MAX_REGEX_CHARS) bad(`"${k}"[${i}] is ${s.length} characters; the limit is ${MAX_REGEX_CHARS}`);
      try { return new RegExp(s); } catch (e) { bad(`"${k}"[${i}] is not a valid regex (${e.message})`); }
    });
  }
  return out;
}

const config = loadConfig(baseRef);
const EXEMPT = config.exempt ?? DEFAULT_EXEMPT;
const INFRA = config.infra ?? DEFAULT_INFRA;
const LEDGERS = config.ledgers ?? DEFAULT_LEDGERS;
const overridden = CONFIG_LISTS.filter(k => has(config, k));
if (overridden.length)
  console.log(`memory-capture: ${overridden.join(", ")} from ${CONFIG_PATH} on ${baseRef}; the other lists keep their defaults`);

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
  fail(`infra diff but no update to ${LEDGERS.length ? LEDGERS.join(" or ") : "a resource ledger (this repo lists none)"} ` +
    `and no "- [RESOURCES] …" line (see curator/SKILL.md).`);

console.log(`memory-capture: OK (${mem}, ${lines.length} line(s))`);
