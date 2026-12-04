#!/usr/bin/env bash
# Origin: project-manager .claude/hooks/check-effort-drift.sh (pm#219). This copy carries claude-toolkit#166's bounded, cached probe.
#
# SessionStart hook — /effort ladder drift guard (client/pm EFFORT_ALLOWLIST; PROTOCOL_ORCH.md "Effort resolution (launch-time)").
#
# Warns (never blocks) when the effort levels Claude Code advertises via
# `claude --help` no longer match the ladder pm validates every effort against
# (EFFORT_ALLOWLIST in client/pm, applied as PROTOCOL_ORCH.md "Effort resolution
# (launch-time)" describes). Silent when they match. On drift it prints a
# reconcile notice; a SessionStart hook surfaces stdout to the session as added
# context, so the human is prompted to reconcile BEFORE relying on any effort.
#
# Why this exists: EFFORT_ALLOWLIST pins concrete level names. If Anthropic
# adds, removes, or renames an --effort level, that list silently goes stale.
# This is the auto-detector for exactly that, so a worker is not the only line
# of defence.
#
# It also checks the role map (MANAGER_ROLE_DURABILITY D22): every non-null
# `effort` in config/roles.json, read through `client/pm roles --json`, must be
# a level this CLI offers, else one `effort drift: roles.json …` line per role.
#
# EXPECTED is the API effort ladder (the `--effort` values). `ultracode` is a
# session MODE (xhigh + standing auto-multi-agent permission), NOT an --effort
# value, so it is intentionally absent here and absent from `claude --help`.
#
# If this fires, reconcile BOTH copies of the ladder: EFFORT_ALLOWLIST in
# client/pm (and its bash twin in client/dispatch-new.sh) AND the EXPECTED line
# just below.
#
# Cost (claude-toolkit#166 item 4): the hook exits 0 silently when `claude` is
# not on PATH. `claude --version` and `claude --help` each run as a background
# process stopped after 5 s (macOS has no timeout(1)): TERM to it and its
# descendants, then KILL to any still alive 1 s later (the grace ends at once
# when the whole tree has exited, so a probe that obeys TERM costs ~5 s). A
# probe that is cut off leaves the hook silent and is retried at the next
# SessionStart. The help text is cached per `claude --version` string in a
# private directory under ${TMPDIR:-/tmp}, so `claude --help` runs once per
# CLI version. Worst case: a --version answering just under 5 s, then an
# uncached --help that ignores TERM, is ~11 s, past the harness's 10 s hook
# timeout. The harness then stops the hook, which is as silent as a cut-off
# probe, and the next SessionStart probes again. The
# watchdog walks the tree with pgrep: without pgrep only the probe itself is
# signalled, and a TERM-ignoring grandchild outlives the hook (its output
# goes to a file, so the hook still ends on time).

set -u

command -v claude >/dev/null 2>&1 || exit 0   # no CLI: nothing to verify

PROBE_SECS=5

tree_pids() {  # tree_pids <pid> — a process and its descendants, leaves first
  local c
  for c in $(pgrep -P "$1" 2>/dev/null); do tree_pids "$c"; done
  echo "$1"
}

# kill_tree runs only in probe()'s watchdog subshell. The probe is the main
# shell's child, and the main shell sits in `wait "$pid"`, so it reaps the
# probe as soon as it exits: no zombie keeps `kill -0` true through the grace.
kill_tree() {  # kill_tree <pid> — TERM the tree; KILL what is left after 1 s
  local pids p i live
  pids="$(tree_pids "$1")"
  for p in $pids; do kill -TERM "$p" 2>/dev/null; done
  for i in 1 2 3 4 5 6 7 8 9 10; do   # the grace ends as soon as the whole tree is gone
    live=""
    for p in $pids; do kill -0 "$p" 2>/dev/null && { live=1; break; }; done
    [ -n "$live" ] || return 0
    sleep 0.1
  done
  # re-walk the tree: a child the probe forked during the grace is KILLed too
  # while the probe is still alive (once it has exited, its orphans are no
  # longer its children and only the first snapshot's pids are KILLed)
  for p in $pids $(tree_pids "$1"); do kill -0 "$p" 2>/dev/null && kill -KILL "$p" 2>/dev/null; done
}

probe() {  # probe <outfile> <args…> — `claude <args>` with stdout to <outfile>,
           # killed after PROBE_SECS; 124 when the watchdog fired
  local out="$1" pid wd st wst
  shift
  claude "$@" >"$out" 2>/dev/null </dev/null &
  pid=$!
  (
    sp=""
    trap '[ -n "$sp" ] && kill "$sp" 2>/dev/null; exit 0' TERM
    sleep "$PROBE_SECS" & sp=$!
    wait "$sp"
    trap '' TERM
    kill_tree "$pid"
    exit 124
  ) >/dev/null 2>&1 &
  wd=$!
  wait "$pid"; st=$?
  kill -TERM "$wd" 2>/dev/null
  wait "$wd"; wst=$?
  [ "$wst" -eq 124 ] && return 124
  return "$st"
}

tmp="$(mktemp "${TMPDIR:-/tmp}/check-effort-drift.XXXXXX" 2>/dev/null)" || exit 0
trap 'rm -f "$tmp"' EXIT

probe "$tmp" --version || exit 0
version="$(head -n1 "$tmp" | tr -c 'A-Za-z0-9._-' '_' | cut -c1-100)"

# The cache directory is this user's own (owned by us, not a symlink, and
# set to 0700 before use, whatever mode an earlier tool left it with), so
# another account on a shared /tmp cannot plant or replace a help text.
help=""
cache=""
cache_dir="${TMPDIR:-/tmp}/claude-effort-drift.$(id -u 2>/dev/null || echo x)"
[ -e "$cache_dir" ] || [ -L "$cache_dir" ] || mkdir -m 700 "$cache_dir" 2>/dev/null
if [ -n "$version" ] && [ -d "$cache_dir" ] && [ ! -L "$cache_dir" ] && [ -O "$cache_dir" ] \
   && chmod 700 "$cache_dir" 2>/dev/null; then
  cache="$cache_dir/help.$version"
fi
if [ -n "$cache" ] && [ -f "$cache" ] && [ ! -L "$cache" ] && [ -O "$cache" ]; then
  help="$(cat "$cache" 2>/dev/null)"
elif probe "$tmp" --help; then
  help="$(cat "$tmp" 2>/dev/null)"
  if [ -n "$cache" ] && [ -n "$help" ]; then
    cp "$tmp" "$cache.$$" 2>/dev/null && mv -f "$cache.$$" "$cache" 2>/dev/null \
      || rm -f "$cache.$$" 2>/dev/null
  fi
else
  exit 0   # cut off or failed: say nothing, probe again next session
fi

# The effort ladder EFFORT_ALLOWLIST (client/pm) is written against, as a RAW
# unordered set — norm() sorts both sides identically (LC_ALL=C), so a reorder
# in the CLI's help can't read as drift and EXPECTED can't drift from a
# hand-sort. Keep in sync with EFFORT_ALLOWLIST. (`ultracode` is a session
# mode, not an --effort value — excluded.)
EXPECTED_SET="low medium high xhigh max"

# Normalise tokens (comma/space/newline-separated) to a stable lowercase, deduped,
# space-joined string. LC_ALL=C pins the sort order so it is locale-independent.
norm() {
  tr ', \t' '\n\n\n' | tr '[:upper:]' '[:lower:]' | grep -v '^$' \
    | LC_ALL=C sort -u | tr '\n' ' ' | sed 's/ *$//'
}

# Parse the choices Claude Code advertises for --effort. Help may render the
# parenthesised, comma-separated list either inline on the --effort line or
# wrapped onto the next line, e.g.:
#   --effort <level>   Effort level for the current session
#                      (low, medium, high, xhigh, max)
# The parse is scoped (toolkit#28 item 3) to the FIRST option-definition-shaped
# --effort line — line-leading whitespace, optional short flag, and no trailing
# flag-name character so `--effort-foo` cannot match — plus its continuation
# line, kept only when it is NOT itself an option-definition line (leading
# whitespace then `-`): without that, when the --effort line carries no choices
# group of its own, the window would hand the NEXT option's "(a, b)" group to
# the comma-preference below (PR#29 advisory). A prose mention of --effort
# elsewhere in the help, or a neighbouring option's own group, can therefore
# not supply the choices. The windowing is a single awk pass — the previous
# `grep -m1 -A1` relied on GNU grep emitting trailing context after the -m
# stop, which BSD/macOS grep does not do, silently dropping the wrapped-choices
# line on Macs (rupert, toolkit#34). Within the window, prefer the group
# containing a comma (the list) over an earlier group like "(default: high)";
# fall back to the first group.
# Extracting the group (vs a hardcoded vocabulary) means a brand-new level name
# still surfaces as drift. (Assumes single-word level names.) If the anchor
# ever misses because help reformats, $actual comes back empty and the loud
# could-not-parse warning below fires — over-strictness fails loud, not silent.
# ($help is the probed or cached `claude --help` text, above.)
groups="$(printf '%s\n' "$help" \
  | awk 'seen { if ($0 !~ /^[[:space:]]*-/) print; exit }
         tolower($0) ~ /^[[:space:]]*(-[a-z][[:space:]]*,[[:space:]]*)?--effort([^a-z0-9-]|$)/ { print; seen=1 }' \
  | grep -oE '\([^()]+\)')"
choices="$(printf '%s\n' "$groups" | grep -m1 ',' || printf '%s\n' "$groups" | head -n1)"
actual="$(printf '%s' "$choices" | tr -d '()' | norm)"

# Empty $actual = could not parse the ladder. Two causes with different
# treatments: `claude` not on PATH (running outside the CLI context — silent
# skip, nothing to verify against) vs. help output present but unparseable
# (Anthropic reformatted --effort help, renamed the flag, etc. — the EXACT
# drift this hook exists to catch, so say so instead of going dark; the human
# check is then the only line of defence and must know that).
if [ -z "$actual" ]; then
  if [ -n "$help" ]; then
    echo "⚠️  /effort ladder could not be verified: 'claude --help' no longer parses" \
         "(--effort help reformatted or flag renamed?). The drift guard is blind —" \
         "verify ORCHESTRATION.md §1.5 by hand and update .claude/hooks/check-effort-drift.sh."
  fi
  exit 0
fi

expected="$(printf '%s' "$EXPECTED_SET" | norm)"
if [ "$actual" != "$expected" ]; then
  cat <<EOF
⚠️  /effort ladder drift detected (ORCHESTRATION.md §1.5).
    Claude Code now advertises --effort: [$actual]
    ORCHESTRATION.md §1.5 is pinned to:   [$expected]
    A level was added, removed, or renamed. Before relying on the per-phase
    effort policy, reconcile §1.5 (the per-phase table + operational notes) AND
    the EXPECTED line in .claude/hooks/check-effort-drift.sh, then flag the human.
EOF
fi

# The role map's efforts (D22). The pm root is found the way fold-wall.sh finds
# it — CLAUDE_PROJECT_DIR, else the cwd, and only when it holds the .pm-root
# marker — so a clone's toolkit copy of this hook skips the check. The role map
# comes only from `client/pm roles --json` (C1.6), never from parsing the file
# here; --no-journal because a broken roles.json is pm's own commands' to
# journal, not every session start's. Nothing is printed for roles when pm
# fails or answers `ok: false` (its fail-safe rows carry no effort anyway).
# The inline parser runs with -I, so a json.py in the cwd is never imported.
# client/pm runs without -I: it imports pm's own client/ modules, and a script
# run by path gets its own directory on sys.path, not the cwd.
root="${CLAUDE_PROJECT_DIR:-$PWD}"
if [ -f "$root/.pm-root" ] && [ -f "$root/client/pm" ]; then
  role_efforts="$(python3 "$root/client/pm" roles --json --no-journal 2>/dev/null \
    | python3 -I -c '
import json, sys
d = json.load(sys.stdin)
if d.get("ok") is True:
    for role, row in d["roles"].items():
        if isinstance(row.get("effort"), str):
            print(role, row["effort"])
' 2>/dev/null)"
  while read -r role eff; do
    [ -n "$role" ] || continue
    case " $actual " in
      *" $eff "*) ;;
      *) echo "effort drift: roles.json $role effort $eff is not offered by this CLI" ;;
    esac
  done <<<"$role_efforts"
fi
exit 0
