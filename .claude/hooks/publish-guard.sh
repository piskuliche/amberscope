#!/usr/bin/env bash
# Origin: project-manager .claude/hooks/publish-guard.sh (pm#219). This is the generic copy every repo gets (claude-toolkit#166); project-manager keeps its own, with its own host patterns.
#
# publish-guard.sh — PreToolUse[Bash] hook, pre-publish runbook pointer.
#
# Distributed to <repo>/.claude/hooks/ by bootstrap.sh --guardrails, which
# registers one event in <repo>/.claude/settings.json (merged, never clobbered
# — scripts/merge-settings.mjs):
#   PreToolUse (matcher Bash) -> publish-guard.sh
#
# Why this exists (project-manager#161, item 3 of pm#158): repos carry their
# load-bearing publish facts in a runbook and a resource ledger, but nothing
# surfaced them at the moment a session was about to publish. In the #158
# field report three container images were published without the repo's
# "read the runbook first" step ever firing; the per-tile engine map was
# rebuilt from memory instead and got it wrong twice. Protocol steps that
# exist only as prose decay with context length — this hook is the mechanical
# half: when a Bash command LOOKS like a publish step, it injects the runbook
# pointer as context BEFORE the command runs.
#
# ADVISORY, NEVER BLOCKING: the command match is heuristic, and a false
# positive on a blocking hook would be worse than the reminder. The hook only
# ever emits additionalContext (verified live 2026-08-07, claude 2.1.224:
# PreToolUse additionalContext reaches the model) and exits 0.
#
# Command patterns: the defaults below cover workflow-dispatched builds and
# container pushes, and name no host, login or org. A repo extends them by
# shipping `.claude/publish-guard-patterns` — one extended regex per line, `#`
# comments allowed — reviewed like any other repo file. Only its first 50
# lines are read, a line longer than 200 characters is ignored (one stderr
# note covers both), and every pattern is matched against at most the first
# 4096 characters of the command, so a repo pattern's regex work is bounded.
#
# The pointer names this repo's operator runbook
# (dev/claude-skills/operator/SKILL.md) and resource ledger (RESOURCES.md)
# only when each file exists; a repo with neither is told to check its
# publish runbook. The repo's own runbook is the authority for what must be
# read; this hook only points at it (a copied runbook drifts).
#
# Cost: python3 starts only when the payload mentions one of the default
# patterns' keywords (docker, podman, gh workflow) — a bash grep decides. A
# repo with `.claude/publish-guard-patterns` skips that prefilter, since its
# patterns can match anything.
#
# The payload goes to python3 on stdin, never as an argument, so a payload of
# any size reaches it. When it cannot be checked (no python3, or a payload
# that does not parse) the hook says so in the advisory instead of staying
# silent.
#
# Known limits (advisory, not a security boundary): the patterns see only the
# command's first 4096 characters, so a publish step later in a long chain
# is not matched; and the prefilter reads the raw JSON, so a keyword the
# harness wrote with \u escapes is not seen and python3 never starts.
#
# Like every .claude/hooks/ guard this must NEVER fail a session: `set -u`
# only, defensive guards instead of -e, always exit 0. Failures append to
# PM_REPRIME_DEBUG=<logfile> when set, /dev/null otherwise.
#
set -u
export LC_ALL=C

payload=""
[ -t 0 ] || payload="$(cat 2>/dev/null || true)"

root="${CLAUDE_PROJECT_DIR:-$PWD}"

# Prefilter: the default patterns' own keywords, on the raw payload with the
# JSON escapes \t \n \r turned to spaces (a tab between `gh` and `workflow`
# arrives as the two characters \t). A superset of the default patterns, so
# no default match is lost; a repo with its own patterns skips it.
if [ ! -e "$root/.claude/publish-guard-patterns" ]; then
  printf '%s' "$payload" | sed 's/\\[tnr]/ /g' \
    | grep -qiE 'docker|podman|gh[[:space:]]+workflow' || exit 0
fi

# The runbook pointer: each file is named only when the repo has it.
runbook="dev/claude-skills/operator/SKILL.md"
ledger="RESOURCES.md"
if [ -f "$root/$runbook" ] && [ -f "$root/$ledger" ]; then
  pointer="BEFORE you continue the publish, read this repo's operator runbook ($runbook) and its resource ledger ($ledger), including any verification procedures they pin (e.g. tag-to-digest checks). Values and maps live there: read them, never rebuild them from memory."
elif [ -f "$root/$runbook" ]; then
  pointer="BEFORE you continue the publish, read this repo's operator runbook ($runbook), including any verification procedures it pins (e.g. tag-to-digest checks)."
elif [ -f "$root/$ledger" ]; then
  pointer="BEFORE you continue the publish, read this repo's resource ledger ($ledger): values and maps live there, never rebuild them from memory."
else
  pointer="Check this repo's publish runbook before running this command."
fi
tail_note="Advisory only — the command is not blocked."

if ! command -v python3 >/dev/null 2>&1; then
  # Fixed ASCII text plus fixed paths: no JSON escaping needed.
  printf '{"hookSpecificOutput":{"hookEventName":"PreToolUse","additionalContext":"%s"}}\n' \
    "publish-guard: could not check this command (python3 is not on PATH), so treat it as a possible publish. $pointer $tail_note"
  exit 0
fi

# read -d '' (not $(cat <<…)): bash 3.2 mis-parses a heredoc inside $(…).
read -r -d '' PG_PY <<'PY'
import json, os, re, sys, traceback

DEFAULT_PATTERNS = [
    r"\bgh\s+workflow\s+run\b",          # workflow-dispatched builds/publishes
    r"\bdocker\s+push\b",
    r"\bdocker\s+buildx\b[^\n]*--push",
    r"\bpodman\s+push\b",
]
MAX_LINES = 50      # lines of .claude/publish-guard-patterns read, at most
MAX_LEN = 200       # characters per pattern line, at most
MAX_CMD = 4096      # characters of the command each pattern is matched against

def advise(head):
    print(json.dumps({"hookSpecificOutput": {
        "hookEventName": "PreToolUse",
        "additionalContext": " ".join(
            [head, os.environ.get("PG_POINTER", ""), os.environ.get("PG_TAIL", "")]),
    }}))

def note(msg):
    try:
        os.write(3, ("publish-guard: " + msg + "\n").encode("utf-8", "replace"))
    except OSError:
        pass

def repo_patterns(path):
    """The repo's extra patterns: the first MAX_LINES lines, each at most
    MAX_LEN characters; returns (patterns, anything_ignored)."""
    pats, ignored = [], False
    try:
        f = open(path, encoding="utf-8", errors="replace")
    except OSError:
        return pats, ignored          # no extras file — defaults only
    with f:
        for _ in range(MAX_LINES):
            line = f.readline(MAX_LEN + 2)          # the line, its \r\n
            if not line:
                return pats, ignored
            if len(line) == MAX_LEN + 2 and not line.endswith("\n"):
                ignored = True                      # too long: skip the rest of it
                while True:
                    rest = f.readline(65536)
                    if not rest or rest.endswith("\n"):
                        break
                continue
            line = line.strip()
            if len(line) > MAX_LEN:
                ignored = True
            elif line and not line.startswith("#"):
                pats.append(line)
        if f.read(1):
            ignored = True                          # lines after MAX_LINES
    return pats, ignored

try:
    try:
        payload = json.loads(sys.stdin.read())
        if not isinstance(payload, dict):
            raise ValueError("not a JSON object")
    except Exception as e:
        advise("publish-guard: could not check this command (the hook payload "
               f"did not parse: {type(e).__name__}), so treat it as a possible publish.")
        raise SystemExit(0)
    ti = payload.get("tool_input")
    cmd = ti.get("command") if isinstance(ti, dict) else None
    if not isinstance(cmd, str) or not cmd:
        raise SystemExit(0)

    extras, ignored = repo_patterns(
        os.path.join(os.environ.get("PG_ROOT") or os.getcwd(), ".claude", "publish-guard-patterns"))
    if ignored:
        note(f".claude/publish-guard-patterns: only the first {MAX_LINES} lines of at "
             f"most {MAX_LEN} characters are read; the rest was ignored")

    text = cmd[:MAX_CMD]
    hit = False
    for pat in DEFAULT_PATTERNS + extras:
        try:
            if re.search(pat, text):
                hit = True
                break
        except re.error:
            continue   # a bad repo-supplied pattern never breaks the guard

    if hit:
        advise("publish-guard: this command matches a publish pattern.")
except SystemExit:
    pass
except Exception:
    traceback.print_exc()   # -> /dev/null unless PM_REPRIME_DEBUG names a log
PY

# fd 3 is the hook's real stderr (the patterns-file note); fd 2 is the debug log.
printf '%s' "$payload" \
  | PG_ROOT="$root" PG_POINTER="$pointer" PG_TAIL="$tail_note" \
    python3 -I -c "$PG_PY" 3>&2 2>>"${PM_REPRIME_DEBUG:-/dev/null}" || true
exit 0
