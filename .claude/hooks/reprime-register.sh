#!/usr/bin/env bash
# Origin: project-manager .claude/hooks/reprime-register.sh (pm#219). This copy carries claude-toolkit#166's pm-checkout gate.
#
# reprime-register.sh — SessionStart hook, post-compaction register re-prime.
#
# Distributed to <repo>/.claude/hooks/ by bootstrap.sh --guardrails, which
# registers one event in <repo>/.claude/settings.json (merged, never clobbered
# — scripts/merge-settings.mjs):
#   SessionStart -> reprime-register.sh
#
# Fires on EVERY SessionStart but acts ONLY when the payload's `source` is
# "compact" (the harness re-runs SessionStart after auto-compact or /compact;
# verified live 2026-08-07, claude 2.1.224: a compact-source hook's
# additionalContext IS injected into the post-compaction context, while tool
# results from before the compaction are replaced by a lossy summary).
#
# Why this exists: the pm coordination protocol enters a session exactly once,
# as a Read tool result driven by CLAUDE.md's "read exactly ONE protocol file"
# pointer (project-manager PROTOCOL_ORCH.md for the Orchestrator at the pm
# root, PROTOCOL_LEAD.md for a lead inside a repositories/ clone). Compaction
# summarizes tool results away — root CLAUDE.md survives (the harness
# re-injects it), the protocol text does not. A long session that compacts
# then runs on whatever the summary kept: role rules, dispatch mechanics, and
# who-leads-what degrade silently. pm-control-plane DESIGN.md §14 names the
# failure mode — "protocol steps that exist only as prose decay with context
# length" — and prescribes restarting at actor boundaries; this hook is the
# structural backstop for the sessions that compact anyway: it re-derives the
# role from cwd (the same .pm-root marker walk as session-hook.sh), orders a
# full protocol re-read BEFORE the next action, and points at the durable
# state files so reorientation starts from the filesystem, not the summary.
#
# Which seat gets which re-prime is decided by the session's OWN cwd, so one
# canonical script serves both: rendered into a work-repo clone it fires for
# lead sessions (protocol + dispatch file + worker note + STATUS pointers);
# rendered into project-manager itself it fires for the Orchestrator (protocol
# + active projects + roster snapshot). It no-ops outside a pm checkout tree,
# so shipping it universally is safe (same rationale as session-hook.sh,
# claude-toolkit#17).
#
# PM-CHECKOUT GATE (claude-toolkit#166 item 3): outside a project-manager
# checkout the hook exits 0 at once — after reading stdin, before python3 or
# any other subprocess, writing nothing (not even `{}`). The gate walks up
# from the payload's cwd (else $PWD) to a directory holding the tracked files
# PROTOCOL_ORCH.md and client/pm; a lead clone under
# <pm>/projects/*/repositories/ is inside one. `.pm-root` is not the gate: it
# is gitignored install-time state a fresh pm clone lacks (the corroborated
# marker walk below still decides the seat). A registration removed upstream
# stays in a repo's merged settings.json, so this early exit is what keeps
# the hook free in every other repo.
#
# The injected block is TRUST-BOUNDED (PR review, project-manager#157): a
# directory only counts as $PM when the .pm-root marker is CORROBORATED by a
# protocol register file beside it, every value read from state files (slugs,
# repo/branch names) is sanitized to a conservative character set and length
# before interpolation, the roster scan carries a time/file budget so the
# 10s hook timeout cannot kill the emit, and the whole block is capped at
# 4 KB — state files are data, never instruction text.
#
# `clear` IS handled (pm#199): a cleared session keeps only CLAUDE.md's
# router — the operator's stated contract is that a long-running seat
# survives /clear as well as compaction, so the register re-prime fires for
# both.
#
# `resume` is handled for an Orchestrator seat only (MANAGER_ROLE_DURABILITY
# C4.6, D29). The hook asks `<pm-root>/client/hooks/seat-role.sh <session_id>
# <transcript_path>` (C4.3's exact form, cut at 2 s) whether the session is a
# manager, and only after it says so reads `resume_reprime` from
# config/seat-hooks.json (`client/hooks/seat_switch.py --get`); it reads no
# seat state of its own. The pm root is CLAUDE_PROJECT_DIR, else this
# script's ../.. (C4.2). A tree with no executable seat-role.sh there — a repo
# outside any pm root, a work-repo clone — gets {} for a `resume` with no
# python3 spawned, and a lead turn is refused by seat-role.sh (PM_TURN_KIND).
# The resume re-prime is the Orchestrator's compact re-prime, the same lines
# in the same order, at the pm root only, journaled as `seat_reprime` with
# `source: resume`. A resumed transcript still holds the last compact
# re-prime (probe P2), so this is a second copy, not the only one.
#
# Like every .claude/hooks/ guard this must NEVER fail a session: `set -u`
# only, defensive guards instead of -e, always exit 0 — a re-prime that
# crashes the session it is priming would be worse than no re-prime. Failures
# are silent by design; to troubleshoot, set PM_REPRIME_DEBUG=<logfile> and
# python tracebacks append there instead of /dev/null.
#
set -u
export LC_ALL=C

# stdin guard (same rationale as session-hook.sh): only read when stdin is a
# pipe — a TTY-attached invocation must not sit blocked until the hook timeout.
payload=""
[ -t 0 ] || payload="$(cat 2>/dev/null || true)"

# pm-checkout gate (header). The payload's cwd, read by the same block as
# session-hook.sh (see there; the block between the markers is
# byte-identical, and tests/pm-only-hooks.sh compares them): builtin
# parameter expansions, linear in the payload; the first "cwd" key with a
# string value in the first 8 KB, with its \\ \" and \/ escapes decoded; a
# cwd with any other escape, or none within 8 KB, falls back to $PWD.
_s="$payload"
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
gate_cwd="${_cwd:-$PWD}"
case "$gate_cwd" in /*) ;; *) exit 0 ;; esac   # relative/garbage: never a pm tree
in_pm_checkout() {  # in_pm_checkout <dir> — at or below PROTOCOL_ORCH.md + client/pm?
  local d="$1"
  while :; do
    [ -f "$d/PROTOCOL_ORCH.md" ] && [ -f "$d/client/pm" ] && return 0
    case "$d" in ""|/) return 1 ;; esac
    d="${d%/*}"
  done
}
in_pm_checkout "$gate_cwd" || exit 0

kill_tree() {  # kill_tree <pid> — TERM a process and its descendants, leaves first
  local c
  for c in $(pgrep -P "$1" 2>/dev/null); do kill_tree "$c"; done
  kill -TERM "$1" 2>/dev/null
}

bounded2() {  # bounded2 <cmd…> — <cmd> cut at 2 s (C4.3's caller bound), 124 on
              # expiry: coreutils `timeout`, else `gtimeout`, else a watchdog
              # (macOS ships neither binary), as session-start.sh's `bounded`
  local t pid wd st wst
  for t in timeout gtimeout; do
    if command -v "$t" >/dev/null 2>&1; then "$t" 2 "$@"; return; fi
  done
  "$@" &
  pid=$!
  (
    sp=""
    trap '[ -n "$sp" ] && kill "$sp" 2>/dev/null; exit 0' TERM
    sleep 2 & sp=$!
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

resume_fields() {  # resume_fields — `resume`, then the session id (when it is
                   # a string of the seat-id shape) and the transcript path
                   # (when a one-line string), one per line; `no` when the
                   # payload is not a JSON object with source `resume`
  python3 -I - "$payload" <<'PY' 2>/dev/null || echo no
import json, re, sys
try:
    p = json.loads(sys.argv[1])
except Exception:
    p = None
if not isinstance(p, dict) or p.get("source") != "resume":
    print("no")
    sys.exit(0)
s, t = p.get("session_id"), p.get("transcript_path")
print("resume")
print(s if isinstance(s, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,64}", s) else "")
print(t if isinstance(t, str) and "\n" not in t and "\r" not in t else "")
PY
}

mode=""
resume_re='"source"[[:space:]]*:[[:space:]]*"resume"'
if [[ $payload =~ $resume_re ]]; then
  root="${CLAUDE_PROJECT_DIR:-}"
  [ -n "$root" ] || root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." 2>/dev/null && pwd)"
  role="$root/client/hooks/seat-role.sh"
  { [ -n "$root" ] && [ -f "$role" ] && [ -x "$role" ]; } || { echo '{}'; exit 0; }
  fields="$(resume_fields)"
  if [ "$(printf '%s\n' "$fields" | sed -n 1p)" = resume ]; then
    psid="$(printf '%s\n' "$fields" | sed -n 2p)"
    ptp="$(printf '%s\n' "$fields" | sed -n 3p)"
    said="$(bounded2 "$role" "$psid" "$ptp" 2>/dev/null)" || { echo '{}'; exit 0; }
    case "$said" in manager|"manager "*) ;; *) echo '{}'; exit 0 ;; esac
    on="$(python3 -I "$root/client/hooks/seat_switch.py" --get resume_reprime 2>/dev/null)"
    [ "$on" = true ] || { echo '{}'; exit 0; }
    mode=resume
  fi
fi

reprime() {  # reprime <mode> — the re-prime for the payload; mode `resume`
             # admits a resume payload (the checks above passed)
python3 -I - "$payload" "$1" <<'PY' 2>>"${PM_REPRIME_DEBUG:-/dev/null}" || true
import json, os, re, subprocess, sys, time, traceback

MAX_OUT = 4096          # cap on injected text — a re-prime must not re-bloat
                        # the context it exists to protect
SCAN_DEADLINE = 3.0     # roster-scan time budget, seconds
SCAN_MAX_FILES = 200    # roster files examined per project, at most
SHOW_ACTIVE = 10        # ACTIVE roster lines printed, at most

def clean(v, n=64):
    """One-line sanitizer for any value read from a state file or payload:
    conservative character whitelist + length cap, so file CONTENT can never
    smuggle newlines/control text into what the model reads as instructions."""
    return re.sub(r"[^\w.@/+-]", "?", str(v))[:n]

def out(lines, seat="", pm_root="", src="", sid="", where=""):
    text = "\n".join(lines)
    if len(text) > MAX_OUT:
        text = text[:MAX_OUT] + "\n[re-prime truncated at 4 KB]"
    print(json.dumps({"hookSpecificOutput": {
        "hookEventName": "SessionStart",
        "additionalContext": text,
    }}))
    # pm#214: a re-prime that actually fired leaves a journal trace — the
    # first question in any future post-incident diagnosis is "was the seat
    # re-primed, and when". Best-effort: a failed append never costs a
    # session, and the silent no-op paths above never reach here.
    try:
        # only a resolved pm root may be journaled into — with pm_root empty
        # the relative join would CREATE a stray var/ in an arbitrary cwd
        # (Rupert pm#218)
        if not pm_root or not os.path.isdir(os.path.join(pm_root, "var")) \
                and not os.path.exists(os.path.join(pm_root, ".pm-root")):
            return
        import time as _t
        rec = {"ts": _t.strftime("%Y-%m-%dT%H:%M:%SZ", _t.gmtime()),
               "event": "seat_reprime", "source": src, "seat": seat,
               "where": where, "sid": sid,
               "bytes": len(text.encode("utf-8", "replace"))}
        os.makedirs(os.path.join(pm_root, "var"), exist_ok=True)
        with open(os.path.join(pm_root, "var", "journal.jsonl"), "a") as jf:
            jf.write(json.dumps(rec) + "\n")
    except Exception:
        pass

try:
    payload = json.loads(sys.argv[1])
    sid = re.sub(r"[^A-Za-z0-9_-]", "", str(payload.get("session_id") or ""))[:64]
    # C4.6: `resume` only for an Orchestrator seat, as decided above
    resume = sys.argv[2] == "resume" and payload.get("source") == "resume"
    if payload.get("source") not in ("compact", "clear") and not resume:
        raise SystemExit(0)
    cwd = payload.get("cwd") or os.getcwd()
    if not os.path.isabs(cwd):
        raise SystemExit(0)   # garbage payload — refuse to walk from it

    # pm-root discovery, same contract as session-hook.sh: walk up from cwd;
    # the first directory containing a .pm-root marker is $PM — but only when
    # a protocol register sits beside the marker (trust corroboration: a bare
    # .pm-root file in a fetched/extracted tree must not make this hook read
    # and inject that tree's state files).
    pm, d = None, os.path.realpath(cwd)
    while True:
        if os.path.exists(os.path.join(d, ".pm-root")) and (
            os.path.exists(os.path.join(d, "PROTOCOL_ORCH.md"))
            or os.path.exists(os.path.join(d, "PROTOCOL_LEAD.md"))
        ):
            pm = d
            break
        parent = os.path.dirname(d)
        if parent == d:
            break
        d = parent
    if pm is None:
        raise SystemExit(0)   # not a pm tree — not our session

    real_cwd = os.path.realpath(cwd)
    rel = os.path.relpath(real_cwd, pm)
    parts = [] if rel == "." else rel.split(os.sep)
    shown_cwd = clean(cwd, 160)

    lines = [
        "== pm re-prime — context was just compacted ==",
        "Tool results from earlier in this session were replaced by a lossy",
        "summary. That includes your read of the protocol register and any",
        "project state files (STATUS.md, plans, roster, dispatch). Do NOT act",
        "from the summary's recollection of protocol rules, role boundaries,",
        "or dispatch state.",
        "",
    ]

    # Lead seat requires a REAL repo segment after repositories/ — a cwd at
    # repositories/ itself (or anything else unrecognized) falls through to
    # the refuse-to-guess branch rather than asserting a seat.
    slug = repo = None
    if "repositories" in parts:
        i = parts.index("repositories")
        if len(parts) > i + 1:
            repo = parts[i + 1]
            if i >= 2 and parts[0] == "projects":
                slug = parts[1]

    if resume and parts:
        raise SystemExit(0)   # a resume re-primes the Orchestrator at the pm root only

    if repo:
        # Lead seat. Layouts (session-hook.sh contract):
        #   v2:     $PM/projects/<slug>/repositories/<repo>/...
        #   legacy: $PM/repositories/<repo>/...
        where = f"repo {clean(repo)}" + (f", project {clean(slug)}" if slug else "")
        lines += [
            f"Your role by cwd ({shown_cwd}): a LEAD ({where}).",
            f"BEFORE your next action: re-read {os.path.join(pm, 'PROTOCOL_LEAD.md')}",
            "(Register A quickstart) IN FULL — open PROTOCOL_LEAD_REFERENCE.md",
            "only through its Where to look table, by line range — then re-read",
            "the dispatch file you are",
            "executing" + (f" (under {os.path.join(pm, 'projects', slug, 'run', 'dispatch')})" if slug else ""),
        ]
        branch = ""
        try:
            r = subprocess.run(
                ["git", "-C", real_cwd, "rev-parse", "--abbrev-ref", "HEAD"],
                capture_output=True, text=True, timeout=5,
            )
            if r.returncode == 0:
                branch = r.stdout.strip().lower().replace("/", "-")
            if branch == "head":   # detached checkout — no branch to name
                branch = ""
        except Exception:
            branch = ""
        note = f"dev/memory/{clean(branch)}.md" if branch else "dev/memory/<branch>.md"
        lines += [
            f"and your worker note {note} in this clone" +
            (f", plus {os.path.join(pm, 'projects', slug, 'memory', 'STATUS.md')}." if slug else "."),
            "Filesystem is authoritative — re-derive state from files, never",
            "from the compaction summary.",
        ]
        out(lines, seat="lead", pm_root=pm, src=payload.get("source", ""),
            sid=sid, where=clean(repo or ""))
        raise SystemExit(0)

    if parts:
        # Inside a pm tree but neither the root nor a repositories/ clone —
        # don't guess; send the session back to CLAUDE.md's register test.
        lines += [
            f"Your role by cwd ({shown_cwd}): UNDETERMINED from cwd alone.",
            f"BEFORE your next action: re-read {os.path.join(pm, 'CLAUDE.md')},",
            "rerun its register quick-test, then re-read the register file it",
            "selects IN FULL.",
        ]
        out(lines, seat="undetermined", pm_root=pm,
            src=payload.get("source", ""), sid=sid, where=shown_cwd[:40])
        raise SystemExit(0)

    # Orchestrator seat (cwd IS the pm root). pm#198: a PM_PROJECT-bound
    # seat (concurrent Orchestrator sessions) is re-primed on ITS project by
    # name — the old singular "the active project's" over a plural list was
    # the highest-probability wrong-project action point after compaction.
    bound = os.environ.get("PM_PROJECT", "").strip()
    bound = clean(bound) if bound else ""
    # validate before trusting (Rupert PR#205 + toolkit#36): the binding
    # must be a single path component — clean() keeps "." and "/", so a
    # traversal value could otherwise satisfy the isdir probe — and must
    # name an existing project.
    if bound and (not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", bound)
                  or bound in (".", "..")
                  or not os.path.isdir(os.path.join(pm, "projects", bound))):
        bound = ""
    yours = (f"projects/{bound}/memory/STATUS.md (your bound project)"
             if bound else
             "YOUR project's memory/STATUS.md (all active projects are "
             "listed below — if more than one is active and no PM_PROJECT "
             "binding is set, ask the operator which is yours before acting)")
    lines += [
        f"Your role by cwd ({shown_cwd}): the ORCHESTRATOR (session at the pm root).",
        f"BEFORE your next action: re-read {os.path.join(pm, 'PROTOCOL_ORCH.md')}",
        f"(Register B) IN FULL, then re-read {yours}",
        "and check the session roster below. Filesystem is",
        "authoritative — re-derive state from files, never from the",
        "compaction summary.",
    ]

    # Durable-state pointers: best-effort AS A WHOLE — the entire section is
    # one guarded appendix, so no state-file surprise (bad JSON types, null
    # fields, unreadable dirs) can suppress the mandatory re-read order above.
    try:
        extra = []
        try:
            with open(os.path.join(pm, "var", "active.json")) as f:
                raw = json.load(f).get("projects", [])
            active = [clean(x) for x in raw if isinstance(x, str)][:SHOW_ACTIVE]
        except Exception:
            active = []
        extra += ["", "-- active projects (var/active.json) --",
                  "  " + (", ".join(active) if active else "(none)")]

        scan_start = time.time()
        truncated = False
        for slug in active:
            roster = os.path.join(pm, "projects", slug, "run", "sessions")
            entries = []
            try:
                names = sorted(os.listdir(roster))
            except Exception:
                names = []
            if len(names) > SCAN_MAX_FILES:
                names, truncated = names[:SCAN_MAX_FILES], True
            for name in names:
                if time.time() - scan_start > SCAN_DEADLINE:
                    truncated = True
                    break
                if not name.endswith(".json"):
                    continue
                p = os.path.join(roster, name)
                try:
                    with open(p) as f:
                        j = json.load(f)
                    age = int((time.time() - os.stat(p).st_mtime) // 60)
                    # manager-tick.sh's liveness rule: ACTIVE iff heartbeat
                    # mtime is within STALE_MIN=10 minutes.
                    state = "ACTIVE" if age <= 10 else "IDLE"
                    entries.append((state, age,
                                    clean(j.get("repo") or "?"),
                                    clean(j.get("branch") or "?")))
                except Exception:
                    continue
            live = [e for e in entries if e[0] == "ACTIVE"]
            extra.append(f"-- roster {slug} ({len(live)} active / {len(entries)} registered) --")
            shown = live[:SHOW_ACTIVE] if live else sorted(entries, key=lambda e: e[1])[:3]
            for state, age, repo, br in shown:
                extra.append(f"  {repo:10s} {br:32s} {state} (last activity {age}m)")
            if live and len(live) > SHOW_ACTIVE:
                extra.append(f"  +{len(live) - SHOW_ACTIVE} more active")
            if not entries:
                extra.append("  (roster empty)")
        if truncated:
            extra.append("  (roster scan truncated — run client/pm status for the full view)")
        lines += extra
    except Exception:
        lines += ["", "(state pointers unavailable — re-read the files directly)"]

    out(lines, seat="orchestrator", pm_root=pm,
        src=payload.get("source", ""), sid=sid, where=bound)
except SystemExit:
    pass
except Exception:
    traceback.print_exc()   # -> /dev/null unless PM_REPRIME_DEBUG names a log
PY
}

if [ "$mode" = resume ]; then
  said="$(reprime resume)"
  if [ -n "$said" ]; then printf '%s\n' "$said"; else echo '{}'; fi
else
  reprime ""
fi
exit 0
