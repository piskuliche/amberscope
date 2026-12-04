#!/usr/bin/env bash
# Origin: project-manager .claude/hooks/fold-wall.sh (pm#219). This copy carries claude-toolkit#166's fixes (stdin payload, fail-closed, pm-checkout gate); project-manager ports them to its own.
#
# fold-wall.sh — PreToolUse[Bash] hook: B3.6's fold wave-gate as a wall
# (pm#160, item 2 of pm#158).
#
# B3.6 makes the fold a wave-gate, but nothing ran `pm fold-gate` unless a
# human typed it — in the #158 field report a full wave was dispatched over an
# unrun gate with 135 unfolded notes. Everything that held that session was
# mechanical; everything that failed depended on someone remembering. This
# hook moves the gate to the mechanical column: while fold dispatches are
# QUEUED (emitted by `pm fold-gate --wave-close --emit` and not yet
# completed), any Bash command that would ENQUEUE new work is denied with the
# pending list and the two legitimate ways forward.
#
# The wall's signal is pure filesystem — queued `NNN-fold-*.md` files under
# projects/<slug>/run/dispatch/<repo>/ for the active projects (the same
# `^\d+-fold-` name contract client/pm's _fold_queued uses; dotfiles and
# done/ excluded). That is exactly the B3.6 hold window: fold-gate --emit
# opens it, dispatch-done closes it. Mid-wave ticker debt deliberately does
# NOT arm the wall (C2: repo notes and thresholds never block mid-wave), and
# no git/pm subprocess runs here — outside a project-manager checkout a
# pure-bash test exits at once, draining stdin unparsed (so the harness never
# writes into a closed pipe) before python could start, and inside one the
# check is a short interpreter run per Bash call.
#
# A project-manager checkout is a root (CLAUDE_PROJECT_DIR, else the cwd)
# holding the tracked files PROTOCOL_ORCH.md and client/pm. `.pm-root` is not
# the test: it is gitignored install-time state that a fresh clone lacks.
# Every repo the baseline installs into gets this hook registered, and a
# registration removed upstream stays in a repo's merged settings.json, so
# this early exit is what keeps it free there (claude-toolkit#166 item 3).
#
# FAIL-CLOSED inside a pm checkout: the payload reaches python3 on stdin
# (never as an argument, which has a size limit), and when python3 is missing
# or the payload does not parse, the command is denied with a reason naming
# the failure — the wall never silently opens (claude-toolkit#166 item 2).
# Without python3 that refuses every Bash command, recovery ones included:
# the override is checked in python, so the fix (python3 on PATH) is the
# operator's, outside the session.
#
# What the wall matches: dispatch-ENQUEUE shapes only — `pm dispatch`,
# `pm op dispatch`, `dispatch-new.sh`. Fold work itself passes (a command
# carrying a standalone `fold` word), and `pm fold-gate --emit` enqueues its
# dispatches via a python subprocess the hook never sees, so the wall cannot
# deadlock its own gate.
#
# Operator override (B3.6's soft-gate semantics survive): set
# PM_FOLD_OVERRIDE=1, or `touch var/fold-override` after recording the
# decision on the ticker (`client/pm op note <slug> …`) — the hook then
# allows the dispatch but injects a reminder that an override is in effect,
# so skipping a fold stays a logged decision, never a silent one. Remove the
# file once the folds land.
#
# Like every .claude/hooks/ guard: `set -u` only, defensive guards, always
# exit 0 — the only non-silent outcomes are the deny JSON and the override
# reminder. Failures append to PM_REPRIME_DEBUG=<logfile> when set.
#
set -u
export LC_ALL=C

# pm-checkout gate (above): outside one this hook costs ~nothing and does
# nothing. Every in-root decision stays in python, where the quote-stripping
# anti-bypass matching lives.
_fw_root="${CLAUDE_PROJECT_DIR:-$PWD}"
if ! { [ -f "$_fw_root/PROTOCOL_ORCH.md" ] && [ -f "$_fw_root/client/pm" ]; }; then
  # Drain the payload unread, so the harness never writes into a closed pipe.
  [ -t 0 ] || cat >/dev/null 2>&1
  exit 0
fi

payload=""
[ -t 0 ] || payload="$(cat 2>/dev/null || true)"

if ! command -v python3 >/dev/null 2>&1; then
  printf '{"hookSpecificOutput":{"hookEventName":"PreToolUse","permissionDecision":"deny","permissionDecisionReason":"%s"}}\n' \
    "fold-wall: python3 is not on PATH, so the fold wave-gate cannot check this command; refusing it (fail-closed). Every Bash command is refused until the operator puts python3 on PATH outside this session and restarts it."
  exit 0
fi

# read -d '' (not $(cat <<…)): bash 3.2 mis-parses a heredoc inside $(…).
read -r -d '' FW_PY <<'PY'
import json, os, re, sys, traceback

ENQUEUE = re.compile(r"(\bpm\s+(op\s+)?dispatch\b|\bdispatch-new\.sh\b)")

def clean(v, n=80):
    """Sanitizer for values echoed into model-facing hook output (slugs,
    repo dirs, queue filenames): whitelist + cap, so a hostile filename
    cannot smuggle instruction-like lines into the deny reason."""
    return re.sub(r"[^\w.-]", "?", str(v))[:n]

try:
    try:
        payload = json.loads(sys.stdin.read())
        if not isinstance(payload, dict):
            raise ValueError("not a JSON object")
    except Exception as e:
        # Fail-closed: a payload the wall cannot read is a command it cannot
        # clear.
        print(json.dumps({"hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": (
                "fold-wall: the hook payload did not parse "
                f"({type(e).__name__}), so the fold wave-gate cannot check "
                "this command; refusing it (fail-closed)."
            ),
        }}))
        raise SystemExit(0)
    ti = payload.get("tool_input")
    cmd = ti.get("command") if isinstance(ti, dict) else None
    if not isinstance(cmd, str):
        cmd = ""
    # Match on a quote-stripped copy: legitimate shell construction like
    # "$ROOT/client/pm" dispatch … or dispa""tch … must not slip past the
    # wall (PR#163 review). Variable indirection (client/pm "$verb") is
    # UNRESOLVABLE from command text and stays a documented residual — the
    # wall guards the model's ordinary command shapes, it is not a sandbox.
    flat = cmd.replace('"', "").replace("'", "")
    if not ENQUEUE.search(flat):
        raise SystemExit(0)

    # toolkit#36: evaluate each command SEGMENT (split on ;, &, |, newline)
    # independently — a chained command must not scope the wall to its first
    # enqueue's project, and the fold-work exemption only excuses the
    # SEGMENT it appears in (`… && echo fold` exempts nothing). The bare
    # \bfold\b test remains an operator convenience for hand-enqueued fold
    # work, not a security boundary — the wall guards ordinary command
    # shapes; it is not a sandbox (header).
    targets = []
    unparsable = False
    any_enqueue = False
    for seg in re.split(r"[;&|\n]+", flat):
        m = ENQUEUE.search(seg)
        if not m:
            continue
        if re.search(r"\bfold\b", seg):   # fold work itself passes the wall
            continue
        any_enqueue = True
        tok = next((t for t in seg[m.end():].split() if not t.startswith("-")), None)
        if tok is None:
            unparsable = True
        else:
            targets.append(tok)
    if not any_enqueue:
        raise SystemExit(0)                # only fold-exempt segments enqueue

    # The root the bash gate checked. A pm clone without an install (no
    # var/active.json, no projects/ queues) arms nothing below.
    root = os.environ.get("FW_ROOT") or os.getcwd()

    # Activation-state trust ladder (Rupert pm#218, deliberate asymmetry):
    # ABSENT or EMPTY active.json = "never activated / mid-write crash
    # window" — the wall stays down (a fresh root has no queues to guard,
    # and an interrupted writer must not block unrelated projects). PRESENT
    # but unreadable/ill-shaped = "unknown state" — fail toward
    # over-blocking by scanning every project with a dispatch tree.
    # Deleting the file to disarm the wall is visible (pm status shows an
    # empty active set) and out of scope: the wall guards ordinary command
    # shapes, not adversarial filesystem surgery (header).
    try:
        with open(os.path.join(root, "var", "active.json")) as f:
            raw = f.read()
        if not raw.strip():
            raise FileNotFoundError
        data = json.loads(raw)
        projs = data.get("projects") if isinstance(data, dict) else None
        if not isinstance(projs, list):
            raise ValueError("active.json: projects is not a list")
        actives = [x for x in projs if isinstance(x, str)]
    except FileNotFoundError:
        actives = []                       # never activated: nothing armed
    except Exception:
        pdir = os.path.join(root, "projects")
        try:
            actives = [d for d in os.listdir(pdir)
                       if os.path.isdir(os.path.join(pdir, d, "run", "dispatch"))]
        except Exception:
            actives = []

    # pm#198: scope the wall to the commands' own target projects (union of
    # every non-exempt enqueue segment's slug); any unparsable or non-active
    # target falls back to ALL actives — over-blocking is the safe direction.
    if unparsable or not targets or any(t not in actives for t in targets):
        scan = actives
    else:
        scan = sorted(set(targets))

    # pm#198: overrides are per-project (var/fold-override.<slug>) so
    # unblocking one project cannot silently disarm another's wave-gate.
    # PM_FOLD_OVERRIDE=1 (env, naturally per-session) and the legacy global
    # var/fold-override are still honored.
    env_override = os.environ.get("PM_FOLD_OVERRIDE") == "1"
    global_override = os.path.exists(os.path.join(root, "var", "fold-override"))

    def overridden(slug):
        return (env_override or global_override
                or os.path.exists(os.path.join(root, "var", f"fold-override.{slug}")))

    pending = []
    waived = []
    pending_slugs = set()
    for slug in scan:
        qd = os.path.join(root, "projects", slug, "run", "dispatch")
        try:
            repos = os.listdir(qd)
        except Exception:
            continue
        for repo in repos:
            if repo == "done":
                continue
            d = os.path.join(qd, repo)
            if not os.path.isdir(d):
                continue
            try:
                names = os.listdir(d)
            except Exception:
                continue
            for n in names:
                if (not n.startswith(".") and n.endswith(".md")
                        and re.match(r"^\d+-fold-", n)):
                    entry = f"{clean(slug)}/{clean(repo)}/{clean(n)}"
                    if overridden(slug):
                        waived.append(entry)
                    else:
                        pending.append(entry)
                        pending_slugs.add(slug)
    if not pending and not waived:
        raise SystemExit(0)

    if not pending:                      # every pending fold is overridden
        print(json.dumps({"hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "additionalContext": (
                "fold-wall: OVERRIDE in effect (var/fold-override.<slug> / "
                "PM_FOLD_OVERRIDE=1) — dispatching past "
                f"{len(waived)} queued fold dispatch(es). B3.6 makes a "
                "skipped fold a logged decision: confirm it is recorded on "
                "the ticker (client/pm op note <slug> ...), and remove the "
                "override file once the folds land."
            ),
        }}))
        raise SystemExit(0)

    shown = sorted(pending)[:6]
    more = f" (+{len(pending) - 6} more)" if len(pending) > 6 else ""
    print(json.dumps({"hookSpecificOutput": {
        "hookEventName": "PreToolUse",
        "permissionDecision": "deny",
        "permissionDecisionReason": (
            "fold-wall (B3.6): the wave is not complete until queued fold "
            "dispatches land — refusing to enqueue new work. Pending: "
            + "; ".join(shown) + more + ". Either run the queued fold "
            "lead turns now (`client/pm run-lead <slug> <repo>` per "
            "pending fold, B1.5), or record an operator override FOR THAT "
            "PROJECT: note the decision on the ticker (client/pm op note "
            "<slug> ...) and `touch var/fold-override.<slug>` (pending: "
            + ", ".join(clean(x, 40) for x in sorted(pending_slugs)[:4])
            + ("…" if len(pending_slugs) > 4 else "") + "; "
            "remove it after the folds land). The global var/fold-override "
            "disarms EVERY project's gate — never use it for one project."
        ),
    }}))
except SystemExit:
    pass
except Exception:
    traceback.print_exc()   # -> /dev/null unless PM_REPRIME_DEBUG names a log
PY

printf '%s' "$payload" \
  | FW_ROOT="$_fw_root" python3 -I -c "$FW_PY" 2>>"${PM_REPRIME_DEBUG:-/dev/null}" || true
exit 0
