#!/usr/bin/env bash
# Origin: project-manager .claude/hooks/session-hook.sh (pm#219). This copy carries claude-toolkit#166's pm-checkout gate.
#
# session-hook.sh — auto-register a Claude Code session into the
# project-manager live roster (the orchestration "who is in flight" view).
#
# Distributed to <repo>/.claude/hooks/ by bootstrap.sh --guardrails, which also
# registers three events in <repo>/.claude/settings.json (merged, never
# clobbered — scripts/merge-settings.mjs):
#   SessionStart -> session-hook.sh register
#   PostToolUse  -> session-hook.sh heartbeat   (file mtime = liveness)
#   SessionEnd   -> session-hook.sh end         (clean deregistration; a crash
#                                                leaves a stale mtime the
#                                                manager reads as dead)
# The PostToolUse wiring means heartbeat costs one bash spawn + stat + touch on
# EVERY tool call. That per-call spawn is an accepted design trade (bounded by
# the hook's 5s timeout, always exit 0 — toolkit#28 item 1): mtime freshness is
# the manager's only liveness signal, so do not "optimize" the heartbeat away.
#
# Reads the hook JSON payload on stdin (fields `cwd`, `session_id`,
# `session_title`). Roster registration is a NO-OP unless cwd is inside a
# project-manager checkout tree — standalone checkouts and the manager
# (pm-root) session are ignored.
#
# PM-CHECKOUT GATE (claude-toolkit#166 item 3): all three actions only
# maintain project-manager's roster, so outside a project-manager checkout
# every one exits 0 at once — after reading stdin, before any subprocess,
# write or title. The gate walks up from the payload's cwd (else $PWD) to a
# directory holding the tracked files PROTOCOL_ORCH.md and client/pm; a lead
# clone under <pm>/projects/*/repositories/ is inside one. `.pm-root` is not
# the gate: it is gitignored install-time state a fresh pm clone lacks (the
# roster walk below still needs it, since only an installed root has a
# roster). Every repo the baseline installs into gets this hook registered,
# and a registration removed upstream stays in a repo's merged settings.json,
# so this early exit is what keeps it free there.
#
# SESSION TITLES: inside a project-manager checkout, on register
# (SessionStart) the hook also emits a `sessionTitle` so every session is
# legible in the Claude app's list:
#   pm lead:        <project>/<repo>:<branch> @<host>
#   any git repo:   <repo>:<branch> @<host>
# High-entropy fields lead because phone lists truncate from the right; the
# host trails (it is usually constant). Override the shape with
# SESSION_TITLE_FORMAT using {project} {repo} {branch} {host} tokens (e.g.
# "{host}-{repo}-{branch}"). A title the user already set (payload
# `session_title`) is never overwritten. Non-git dirs get no title.
# The DEFAULT formats are a stability contract: re-rendering this hook renames
# every session list entry, so changing them is a breaking change — coordinate
# like any cross-repo contract (META.md). Titling costs one extra git
# subprocess per SessionStart (not per tool call); heartbeat/end are unchanged.
#
# PM-root discovery (v2, layout-agnostic — a cross-repo contract, see
# claude-toolkit/META.md): walk up from cwd; the first directory containing a
# `.pm-root` marker file is $PM. Legacy fallback for pre-marker checkouts: a
# dir with scripts/sync-project.sh AND a repositories/ dir. Lead + roster
# derivation by layout:
#   v2:     $PM/projects/<project>/repositories/<repo>/...
#           roster $PM/projects/<project>/run/sessions/<repo>-<session_id>.json
#   legacy: $PM/repositories/<repo>/...
#           roster $PM/dev/memory/_sessions/<repo>-<session_id>.json
# (roster paths are gitignored in project-manager — live process state, not
# history). The marker beats sniffing for scripts because it survives script
# renames and the projects/<slug>/ layout migration.
#
# Like every .claude/hooks/ guard this must NEVER fail a session: `set -u`
# only, defensive guards instead of -e, always exit 0 — registration is
# telemetry, not a gate. (The project-manager prototype ran set -e and needed
# an if-guard fix for exactly this; don't reintroduce it.)
#
set -u
export LC_ALL=C   # exported: sed/date/git below must be locale-deterministic too

ACTION="${1:-register}"

# Dispatch the payload-free actions BEFORE any discovery: --install-help and
# unknown actions must work from any directory, but the pm-root walk and the
# empty-SID guard below exit 0 first, which made them unreachable (rupert,
# toolkit#34).
case "$ACTION" in
  register|heartbeat|end) ;;
  --install-help)
    cat <<'HELP'
Installed automatically by claude-toolkit's bootstrap.sh --guardrails (copies
this file into <repo>/.claude/hooks/ and merges three hook events into
<repo>/.claude/settings.json via scripts/merge-settings.mjs). For a hand
install, merge this into .claude/settings.json:

  "hooks": {
    "SessionStart": [{ "hooks": [{ "type": "command",
        "command": "bash \"${CLAUDE_PROJECT_DIR:-.}/.claude/hooks/session-hook.sh\" register",
        "timeout": 10 }] }],
    "PostToolUse":  [{ "hooks": [{ "type": "command",
        "command": "bash \"${CLAUDE_PROJECT_DIR:-.}/.claude/hooks/session-hook.sh\" heartbeat",
        "timeout": 5 }] }],
    "SessionEnd":   [{ "hooks": [{ "type": "command",
        "command": "bash \"${CLAUDE_PROJECT_DIR:-.}/.claude/hooks/session-hook.sh\" end",
        "timeout": 5 }] }]
  }
HELP
    exit 0
    ;;
  *)
    echo "usage: session-hook.sh {register|heartbeat|end|--install-help}" >&2
    exit 0
    ;;
esac

# --- read hook payload (JSON on stdin); tolerate missing/empty ---
# Only the lifecycle actions reach this point, and stdin is read only when it
# is a pipe.
INPUT=""
[ -t 0 ] || INPUT="$(cat 2>/dev/null || true)"

# The payload's cwd, by builtin parameter expansions only (no subprocess, no
# regex over the value, no per-character loop, so the cost stays linear in
# the payload: ~30 ms for the worst 8 KB): the value of the first "cwd"
# token that is a key with a string value (a "cwd" string value before it is
# passed over, up to 32 tokens), within the payload's first 8 KB, as json_get
# below finds fields (see there for why the first occurrence, and why 8 KB).
# Its \\ \" and \/ escapes are decoded: \\ and \" are parked as the control
# characters \034 and \035 (which a JSON string never holds raw; \001 and
# \177 are bash's own internal markers), the value is cut at the first
# remaining quote, \/ becomes /, and the parked characters are restored. A
# cwd with any other escape (\u…, \n…), or none within 8 KB, falls back to
# $PWD. Every pattern and replacement is a quoted variable, so bash 5.2's
# patsub_replacement and bash 3.2's quoting agree. The block between the
# markers is byte-identical in reprime-register.sh (tests/pm-only-hooks.sh
# compares them).
_s="$INPUT"
# >>> payload cwd parser (in: $_s, the payload; out: $_cwd, or empty)
_cwd=""
_s="${_s:0:8192}"
_b='\'; _q='"'; _f=$'\034'; _g=$'\035'; _n=0
while [ "$_n" -lt 32 ]; do
  case "$_s" in *'"cwd"'*) ;; *) _s=""; break ;; esac
  _s=${_s#*'"cwd"'}
  [[ $_s =~ ^[[:space:]]*:[[:space:]]*\" ]] && break
  _n=$((_n + 1))
done
if [ -n "$_s" ] && [[ $_s =~ ^[[:space:]]*:[[:space:]]*\" ]]; then
  _s=${_s:${#BASH_REMATCH[0]}}
  _s=${_s//"$_b$_b"/"$_f"}
  _s=${_s//"$_b$_q"/"$_g"}
  case "$_s" in
    *"$_q"*)
      _s=${_s%%"$_q"*}
      _s=${_s//"$_b/"/"/"}
      case "$_s" in
        *"$_b"*) ;;
        *) _s=${_s//"$_f"/"$_b"}; _cwd=${_s//"$_g"/"$_q"} ;;
      esac ;;
  esac
fi
unset _s _b _q _f _g _n
# <<< payload cwd parser
CWD="${_cwd:-$PWD}"
case "$CWD" in /*) ;; *) exit 0 ;; esac   # relative/garbage cwd: the walks
                                          # below would never hit "/"

# in_pm_checkout <dir>: is <dir> at or below a project-manager checkout (a
# directory holding PROTOCOL_ORCH.md and client/pm)? Builtins only.
in_pm_checkout() {
  local d="$1"
  while :; do
    [ -f "$d/PROTOCOL_ORCH.md" ] && [ -f "$d/client/pm" ] && return 0
    case "$d" in ""|/) return 1 ;; esac
    d="${d%/*}"
  done
}
in_pm_checkout "$CWD" || exit 0

json_get() {
  # Extract a flat string field from the hook JSON without requiring jq.
  # FIRST occurrence wins (grep -o emits leftmost matches in order): the real
  # hook fields (cwd, session_id, session_title) sit at the head of the
  # payload, while tool_input/tool_response — text the model or a read file
  # can shape, which may embed a decoy "cwd": "..." — trails it. The previous
  # greedy-sed parse bound to the LAST occurrence, letting payload content
  # spoof these fields on every tool call (rupert, toolkit#34). The 8 KB bound
  # also keeps a multi-MB tool_response from costing three full-payload regex
  # passes per heartbeat. A value containing an escaped quote truncates at the
  # escape — safe side; filename use goes through fname_safe regardless.
  printf '%s' "$INPUT" | head -c 8192 \
    | grep -oE "\"$1\"[[:space:]]*:[[:space:]]*\"[^\"]*\"" | head -1 \
    | sed 's/^[^:]*:[[:space:]]*"//; s/"$//'
}
SID="$(json_get session_id)"   # may be empty — roster writes are skipped below
CUR_TITLE="$(json_get session_title)"

# fname_safe: payload-shaped values become FILENAME components — collapse
# anything outside a conservative set so a hostile session_id ("../../x")
# cannot steer the roster write outside its directory.
fname_safe() { printf '%s' "$1" | tr -c 'A-Za-z0-9._-' '_' | cut -c1-120; }

json_esc() {
  # escape backslash + double quote so embedded values cannot break the roster
  # JSON — branch names and cwd are user-shaped strings. Order matters:
  # backslashes first. Remaining control bytes in [0x01-0x1F] (raw they are
  # invalid JSON per RFC 8259; \n/\t/\r are already escaped above) are STRIPPED
  # rather than \u-escaped — they carry no roster value, and stripping keeps
  # the no-jq constraint (toolkit#28 item 4). 0x00 is moot: a NUL cannot
  # survive into a bash variable. The tr subprocess runs only on the register/
  # title paths, never on the per-tool-call heartbeat.
  local v="$1"
  v="${v//\\/\\\\}"
  v="${v//\"/\\\"}"
  v="${v//$'\n'/\\n}"; v="${v//$'\t'/\\t}"; v="${v//$'\r'/\\r}"
  printf '%s' "$v" | tr -d '\000-\010\013\014\016-\037'
}

# emit_title <project> <repo-dir>: print the SessionStart JSON that names the
# session. Respects a user-set title; silent outside git repos. The repo field
# is the basename of the enclosing git toplevel of <repo-dir> — for pm leads
# that is the lead repo; for the manager/fallback path it is whatever repo
# encloses cwd (usually project-manager, but derived, not assumed).
emit_title() {
  local project="$1" repo_dir="$2" repo branch host title fmt gitinfo chunk
  [ -n "$CUR_TITLE" ] && return 0            # user named it — never overwrite
  # two subprocesses on the common path (a combined rev-parse would fatal on
  # an unborn branch — a freshly-init'd repo has no HEAD to resolve, while
  # `branch --show-current` handles unborn fine and detached falls back)
  gitinfo="$(git -C "$repo_dir" rev-parse --show-toplevel 2>/dev/null)" || return 0
  repo="$(basename "$gitinfo")"
  branch="$(git -C "$repo_dir" branch --show-current 2>/dev/null)"
  [ -n "$branch" ] || branch="$(git -C "$repo_dir" rev-parse --short HEAD 2>/dev/null || echo '?')"
  host="$(hostname -s 2>/dev/null || echo '?')"
  fmt="${SESSION_TITLE_FORMAT:-}"
  if [ -z "$fmt" ]; then
    if [ -n "$project" ]; then fmt="{project}/{repo}:{branch} @{host}"; else fmt="{repo}:{branch} @{host}"; fi
  fi
  # single pass over the FORMAT; substituted values are never rescanned, so a
  # repo/branch literally containing "{host}" cannot be re-substituted
  title=""
  while [ -n "$fmt" ]; do
    case "$fmt" in
      "{project}"*) title="$title$project"; fmt="${fmt#\{project\}}" ;;
      "{repo}"*)    title="$title$repo";    fmt="${fmt#\{repo\}}" ;;
      "{branch}"*)  title="$title$branch";  fmt="${fmt#\{branch\}}" ;;
      "{host}"*)    title="$title$host";    fmt="${fmt#\{host\}}" ;;
      *)
        chunk="${fmt%%\{*}"
        if [ "$chunk" = "$fmt" ]; then title="$title$fmt"; fmt=""
        elif [ -n "$chunk" ]; then title="$title$chunk"; fmt="${fmt#"$chunk"}"
        else title="$title{"; fmt="${fmt#\{}"     # literal brace, not a token
        fi ;;
    esac
  done
  printf '{"hookSpecificOutput":{"hookEventName":"SessionStart","sessionTitle":"%s"}}\n' \
    "$(json_esc "$title")"
}

# --- locate the project-manager root by walking up from cwd ---
find_pm() {
  local d="$1"
  while [ -n "$d" ] && [ "$d" != "/" ]; do
    if [ -f "$d/.pm-root" ]; then printf '%s' "$d"; return 0; fi
    if [ -f "$d/scripts/sync-project.sh" ] && [ -d "$d/repositories" ]; then
      printf '%s' "$d"; return 0             # legacy (pre-.pm-root) checkout
    fi
    d="$(dirname "$d")"
  done
  return 1
}
PM="$(find_pm "$CWD" || true)"
if [ -z "$PM" ]; then
  # not a pm tree: no roster, but still name the session for the app list
  [ "$ACTION" = "register" ] && emit_title "" "$CWD"
  exit 0
fi

# --- derive (project, repo) and the roster location from the layout ---
PROJECT="" REPO="" DIR="" REPO_DIR=""
# Segment-exact parse (a case glob's * matches "/" — a naive pattern would
# misattribute $PM/projects/a/x/repositories/y to project "a"): take the
# first segment as the project, then REQUIRE the literal next segment to be
# "repositories".
case "$CWD" in
  "$PM"/projects/*)
    rel="${CWD#"$PM"/projects/}"
    PROJECT="${rel%%/*}"
    rest="${rel#"$PROJECT"}"; rest="${rest#/}"
    case "$rest" in
      repositories/*) REPO="${rest#repositories/}"; REPO="${REPO%%/*}" ;;
      *) exit 0 ;;
    esac
    DIR="$PM/projects/$PROJECT/run/sessions"
    REPO_DIR="$PM/projects/$PROJECT/repositories/$REPO"
    ;;
  "$PM"/repositories/*)
    rel="${CWD#"$PM"/repositories/}"
    REPO="${rel%%/*}"
    DIR="$PM/dev/memory/_sessions"
    REPO_DIR="$PM/repositories/$REPO"
    ;;
  *)
    [ "$ACTION" = "register" ] && emit_title "" "$CWD"   # manager/other: repo derived from cwd's git toplevel
    exit 0
    ;;
esac
case "$REPO" in ""|.|..) exit 0 ;; esac
case "$PROJECT" in .|..) exit 0 ;; esac

# No session_id in the payload -> no stable per-session identity. A shared
# fallback filename ("<repo>-nosid.json") would collapse concurrent no-id
# sessions onto ONE roster file — the first SessionEnd deletes it and the
# manager reads the survivor as dead (toolkit#28 item 2). A PID cannot
# substitute: register/heartbeat/end are separate processes, so a PID-keyed
# name would never re-match across the lifecycle. Skip roster writes entirely;
# session titling still works.
if [ -z "$SID" ]; then
  [ "$ACTION" = "register" ] && emit_title "$PROJECT" "$REPO_DIR"
  exit 0
fi

F="$DIR/$(fname_safe "$REPO")-$(fname_safe "$SID").json"

case "$ACTION" in
  register)
    mkdir -p "$DIR" 2>/dev/null || exit 0
    # --show-current exits 0 with EMPTY output on detached HEAD, so an `||`
    # fallback alone never fires there — fall back to detached@<short-sha>
    # (toolkit#28 item 6; emit_title already handles empty for titles).
    BRANCH="$(git -C "$REPO_DIR" branch --show-current 2>/dev/null || true)"
    if [ -z "$BRANCH" ]; then
      BRANCH="$(git -C "$REPO_DIR" rev-parse --short HEAD 2>/dev/null)" \
        && BRANCH="detached@$BRANCH" || BRANCH="?"
    fi
    NOW="$(date -u +%Y-%m-%dT%H:%M:%SZ 2>/dev/null || echo '?')"
    # tmp + mv: the manager may read the roster at any moment (atomic write).
    # No pre-write sweep of sibling .tmp files: a concurrent register's sweep
    # could delete THIS process's tmp between its printf and mv, losing the
    # roster entry entirely (rupert, toolkit#34). An orphaned .tmp.<pid> from
    # a SIGKILL is harmless — the manager reads only *.json roster names.
    TMP="$F.tmp.$$"
    if printf '{"repo":"%s","project":"%s","branch":"%s","session_id":"%s","cwd":"%s","started":"%s","status":"active"}\n' \
        "$(json_esc "$REPO")" "$(json_esc "$PROJECT")" "$(json_esc "$BRANCH")" \
        "$(json_esc "$SID")" "$(json_esc "$CWD")" "$(json_esc "$NOW")" > "$TMP" 2>/dev/null; then
      mv -f "$TMP" "$F" 2>/dev/null || rm -f "$TMP" 2>/dev/null
    fi
    emit_title "$PROJECT" "$REPO_DIR"
    ;;
  heartbeat)
    if [ -f "$F" ]; then touch "$F" 2>/dev/null || true; fi  # mtime = liveness; cheap
    ;;
  end)
    rm -f "$F" 2>/dev/null || true
    ;;
esac
exit 0
