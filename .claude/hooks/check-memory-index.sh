#!/usr/bin/env bash
# Canonical copy: project-manager .claude/hooks/check-memory-index.sh (pm#219); claude-toolkit guardrails/claude/hooks/ is synced from it.
#
# SessionStart hook — auto-memory index truncation guard (ATTMOS/claude-toolkit#10).
#
# Warns (never blocks) when this project's Claude Code auto-memory index —
# ~/.claude/projects/<encoded-project-path>/memory/MEMORY.md — risks silent
# truncation at session start, or when index hygiene drifts. Silent when healthy.
#
# Why this exists: the harness loads MEMORY.md WHOLE at session start, up to an
# observed cap of ~24 KB. Everything past the cap is silently dropped, and since
# entries are appended newest-at-top, the OLDEST entries — often the most
# foundational facts — are the ones that fall off, with no visible symptom.
# Observed on orbit 2026-07: a 59 KB / 154-entry index where everything past
# entry #68 never reached context.
#
# CAP_BYTES is observed harness behavior, NOT a documented contract — if the
# harness changes its load budget, tune the constant here.
#
# Checks (all warn-only; the hook always exits 0):
#   1. total index size vs WARN_BYTES / CAP_BYTES  — the binding constraint is
#      entry-count x line-length, and this is its integral
#   2. over-long index lines (> LINE_MAX bytes)    — the "one line per memory" rule
#   3. entry lines with no (file.md) link          — index-only blobs; truncation
#      DESTROYS these (no topic file holds the detail)
#   4. topic files missing a valid frontmatter type: (user|feedback|project|reference)
#
# All length math runs under LC_ALL=C so awk length() counts BYTES — the cap is
# a byte budget, and multi-byte characters (em-dashes are 3 bytes in UTF-8) would
# otherwise make char counts disagree with `wc -c`.
#
# Remediation when it fires (see also practices/claude-code-practices.md
# "Auto-memory index hygiene" in claude-toolkit):
#   - move index-only detail into the entry's topic file; keep each index line
#     to title + a short hook
#   - roll up chronological logs (releases, deploys, incident history) into ONE
#     topic file with one index line — layer-2 recall still surfaces the detail
#     by matching the topic file's description:
#   - order durable facts (feedback / reference / working style) at the TOP of
#     MEMORY.md; if the file ever overflows again, truncation then eats
#     re-derivable history first instead of the foundational facts

set -u

CAP_BYTES=24576   # observed session-start load cap (~24 KB); past this = dropped
WARN_BYTES=20480  # start nagging at 20 KB so there is runway to compact calmly
LINE_MAX=200      # "one line per memory" target for an index entry, in BYTES

# ---- locate this project's memory dir ----
# The harness encodes the project path into a directory name. Observed rule:
# path separators (and other punctuation) become dashes, e.g.
#   /Users/x/Work/my.repo  ->  -Users-x-Work-my-repo
# Try the strict all-non-alphanumeric encoding first, then the slash/dot-only
# variant. If neither directory exists, exit silently — that is INTENTIONAL:
# either the project has no memory yet, or the harness encoding changed; a
# warn-only startup hook must never noise every session over its own plumbing.
# (Future improvement: scan $HOME/.claude/projects/*/memory and match the dir
# whose name equals an encoding of "$proj".)
proj="${CLAUDE_PROJECT_DIR:-$PWD}"
# HOME can be unset in bare hook/CI/test environments; under `set -u` a bare
# $HOME expansion below would then abort with an unbound-variable error,
# breaking the never-block contract (toolkit#28 item 5). No HOME means no
# ~/.claude to probe — skip silently.
[ -n "${HOME:-}" ] || exit 0
mem=""
for enc in "$(printf '%s' "$proj" | sed 's|[^A-Za-z0-9-]|-|g')" \
           "$(printf '%s' "$proj" | sed 's|[/.]|-|g')"; do
  if [ -d "$HOME/.claude/projects/$enc/memory" ]; then
    mem="$HOME/.claude/projects/$enc/memory"
    break
  fi
done
[ -n "$mem" ] || exit 0
index="$mem/MEMORY.md"
[ -f "$index" ] || exit 0

warnings=""
append() { warnings="${warnings}${warnings:+
}    - $1"; }

# ---- 1. total size vs the load cap ----
size=$(wc -c < "$index" | tr -d ' ')
if [ "$size" -gt "$CAP_BYTES" ]; then
  # Find the entry number at which cumulative bytes cross the cap — everything
  # past it silently fails to load. APPROXIMATE by design: cum advances over
  # every line (headings/blanks consume cap budget too), so the boundary can
  # land between entries; the message says "~#N" accordingly.
  cutoff=$(LC_ALL=C awk -v cap="$CAP_BYTES" '
    /^- / { n++ }
    { cum += length($0) + 1 }
    !hit && cum > cap { cutoff = n; hit = 1 }
    END { print (hit ? cutoff : "?") }' "$index")
  append "OVER CAP: ${size} bytes > ${CAP_BYTES} — entries past ~#${cutoff:-?} are silently DROPPED at session start. Compact / roll up NOW."
elif [ "$size" -gt "$WARN_BYTES" ]; then
  append "size ${size} bytes is past the ${WARN_BYTES}-byte warning line (cap ~${CAP_BYTES}). Compact before it truncates."
fi

# ---- 2. over-long index lines ----
lenstats=$(LC_ALL=C awk -v max="$LINE_MAX" \
  '{ l = length($0); if (l > max) n++; if (l > big) big = l } END { printf "%d %d", n, big }' "$index")
overlong=${lenstats%% *}
longest=${lenstats##* }
if [ "${overlong:-0}" -gt 0 ]; then
  append "${overlong} index line(s) exceed ${LINE_MAX} bytes (longest: ${longest}). One line per memory: title + short hook; detail belongs in the topic file."
fi

# ---- 3. entry lines with no topic-file link ----
# An index line without a (file.md) link is an index-ONLY blob: if the index
# truncates, that knowledge has no topic file to survive in. The link pattern
# accepts a fragment or title after the filename — "](topic.md)", "](topic.md#s)",
# '](topic.md "title")' — while still rejecting non-.md targets like "(x.mdx)".
# `grep -c` prints the count even when it exits 1 (zero matches), so `|| true`
# only suppresses the status code; a hard grep error yields an empty string,
# which ${unlinked:-0} treats as 0 — acceptable for a warn-only hook.
unlinked=$(grep '^- ' "$index" 2>/dev/null | grep -Evc '\]\([^)]*\.md([#)"[:space:]])' || true)
if [ "${unlinked:-0}" -gt 0 ]; then
  append "${unlinked} entry line(s) have no (file.md) link — index-only detail that truncation would destroy. Fold each into a topic file."
fi

# ---- 4. topic files missing a valid frontmatter type ----
# Validate only the YAML frontmatter (the lines between the opening --- on
# line 1 and the closing ---), so a "type:" mention in the body cannot
# satisfy the check. A file with no frontmatter at all counts as untyped.
# Both delimiter matches tolerate trailing whitespace incl. \r (CRLF files).
untyped=0
for f in "$mem"/*.md; do
  [ -e "$f" ] || continue   # unmatched glob: no topic files -> nothing to check
  [ "$(basename "$f")" = "MEMORY.md" ] && continue
  awk 'NR==1 { if ($0 !~ /^---[[:space:]]*$/) exit; next } /^---[[:space:]]*$/ { exit } { print }' "$f" \
    | grep -Eq '^[[:space:]]*type:[[:space:]]*(user|feedback|project|reference)[[:space:]]*$' \
    || untyped=$((untyped + 1))
done
if [ "$untyped" -gt 0 ]; then
  append "${untyped} topic file(s) lack a valid frontmatter type: (user|feedback|project|reference)."
fi

[ -z "$warnings" ] && exit 0

cat <<EOF
⚠️  Auto-memory index needs maintenance ($index):
$warnings
    Recipe: move index-only detail into topic files; roll up chronological logs
    (releases/deploys) into ONE topic file + one index line; keep durable facts
    (feedback/reference) at the TOP so overflow eats re-derivable history first.
    Layer-2 recall matches topic-file descriptions, so de-indexed detail stays
    recallable. Thresholds are tunables at the top of this hook.
EOF
exit 0
