#!/usr/bin/env bash
#
# sync-claude-skills.sh
#
# Symlinks each skill under dev/claude-skills/<actor>/ into
# ~/.claude/skills/<prefix>-<actor>/ so Claude Code auto-discovers them.
#
# Claude Code discovers personal skills exactly one level deep
# (~/.claude/skills/<name>/SKILL.md). A single symlink for the whole
# dev/claude-skills/ directory buries every skill one level too deep, so
# this script links each actor skill individually instead.
#
# Source of truth = dev/claude-skills/ in the repo. The entries under
# ~/.claude/skills/ are symlinks, never copies — edit in the repo and the
# changes take effect on the next Claude Code session.
#
# --status and --unlink find links by following symlink targets back into
# this repo, so they operate on every link this repo created regardless of
# the --name prefix used to create them (and also clean up the old
# whole-directory link from earlier versions of this script).
#
# Usage:
#   ./dev/claude-skills/sync-claude-skills.sh            # link all skills (default)
#   ./dev/claude-skills/sync-claude-skills.sh --unlink   # remove this repo's links
#   ./dev/claude-skills/sync-claude-skills.sh --status   # show current state
#   ./dev/claude-skills/sync-claude-skills.sh --name foo # override the name prefix
#
set -euo pipefail

# --- locate repo root and source dir ---
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(git -C "$SCRIPT_DIR" rev-parse --show-toplevel 2>/dev/null || true)"

if [[ -z "$REPO_ROOT" ]]; then
  echo "error: not inside a git repo" >&2
  exit 1
fi

SRC="$REPO_ROOT/dev/claude-skills"

if [[ ! -d "$SRC" ]]; then
  echo "error: $SRC does not exist" >&2
  exit 1
fi

# --- parse args ---
MODE="link"
NAME_OVERRIDE=""

while [[ $# -gt 0 ]]; do
  case "$1" in
    --unlink) MODE="unlink"; shift ;;
    --status) MODE="status"; shift ;;
    --name)
      [[ $# -ge 2 ]] || { echo "error: --name requires a value" >&2; exit 2; }
      NAME_OVERRIDE="$2"
      # Single safe path component only: a value like "../../x" would create
      # links outside the skills dir that --unlink/--status (which scan only
      # DST_ROOT) could never clean up (rupert, toolkit#34).
      case "$NAME_OVERRIDE" in
        ''|*[!A-Za-z0-9._-]*|.|..)
          echo "error: --name must be a single path component (A-Za-z0-9._- only)" >&2; exit 2 ;;
      esac
      shift 2 ;;
    -h|--help)
      sed -n '2,27p' "$0" | sed 's/^# \?//'
      exit 0
      ;;
    *) echo "error: unknown arg: $1" >&2; exit 2 ;;
  esac
done

# --- determine name prefix (from git remote, falling back to dir name) ---
if [[ -n "$NAME_OVERRIDE" ]]; then
  PREFIX="$NAME_OVERRIDE"
else
  REMOTE_URL="$(git -C "$REPO_ROOT" config --get remote.origin.url 2>/dev/null || true)"
  if [[ -n "$REMOTE_URL" ]]; then
    # Strip .git suffix and take the last path segment: git@github.com:ATTMOS/vcm.git -> vcm
    PREFIX="$(basename -s .git "$REMOTE_URL")"
  else
    PREFIX="$(basename "$REPO_ROOT")"
  fi
fi

DST_ROOT="${CLAUDE_SKILLS_DIR:-$HOME/.claude/skills}"

# --- enumerate skills in the repo (an actor dir is anything with a SKILL.md) ---
SKILL_DIRS=()
for d in "$SRC"/*/; do
  [[ -f "${d}SKILL.md" ]] && SKILL_DIRS+=("${d%/}")
done

# Does a symlink target point at this repo's source dir (a per-skill link or
# the legacy whole-directory link)?
points_into_src() {
  local target="$1"
  [[ "$target" == "$SRC" || "$target" == "$SRC/"* ]]
}

# Emit every symlink under DST_ROOT that this repo owns, one "name<TAB>target"
# per line.
owned_links() {
  [[ -d "$DST_ROOT" ]] || return 0
  local entry target
  for entry in "$DST_ROOT"/*; do
    [[ -L "$entry" ]] || continue
    target="$(readlink "$entry")"
    if points_into_src "$target"; then
      printf '%s\t%s\n' "$(basename "$entry")" "$target"
    fi
  done
}

# --- actions ---
case "$MODE" in
  status)
    echo "prefix:   $PREFIX"
    echo "source:   $SRC"
    echo "target:   $DST_ROOT"
    echo

    reported=$'\n'   # newline-delimited set of link names already shown below
    conflicts=0
    if [[ ${#SKILL_DIRS[@]} -eq 0 ]]; then
      echo "no skills found under $SRC (no <actor>/SKILL.md directories)"
    else
      echo "skills in repo:"
      for d in "${SKILL_DIRS[@]}"; do
        actor="$(basename "$d")"
        link_name="$PREFIX-$actor"
        dst="$DST_ROOT/$link_name"
        if [[ -L "$dst" && "$(readlink "$dst")" == "$d" ]]; then
          echo "  linked ✓   $link_name -> $d"
          reported+="$link_name"$'\n'
        elif [[ -L "$dst" ]] && points_into_src "$(readlink "$dst")"; then
          # Our link, but pointing at the wrong/removed actor — re-link fixes it.
          echo "  stale      $link_name -> $(readlink "$dst") (re-link to fix)"
          reported+="$link_name"$'\n'
        elif [[ -e "$dst" || -L "$dst" ]]; then
          echo "  conflict   $link_name (exists, not our symlink)"
          conflicts=$((conflicts + 1))
        else
          echo "  not linked $link_name"
        fi
      done
    fi

    # Surface any other links pointing into this repo not already shown above:
    # custom --name prefixes, the legacy whole-dir link, or links for skills
    # since removed from the repo.
    extra=""
    while IFS=$'\t' read -r name target; do
      [[ -z "$name" ]] && continue
      [[ "$reported" == *$'\n'"$name"$'\n'* ]] && continue  # already reported above
      extra+="  other      $name -> $target"$'\n'
    done < <(owned_links)
    if [[ -n "$extra" ]]; then
      echo
      echo "other links pointing into this repo:"
      printf '%s' "$extra"
      echo "  (remove with --unlink)"
    fi

    if [[ "$conflicts" -gt 0 ]]; then
      exit 1
    fi
    ;;

  link)
    mkdir -p "$DST_ROOT"

    if [[ ${#SKILL_DIRS[@]} -eq 0 ]]; then
      echo "error: no skills found under $SRC (no <actor>/SKILL.md directories)" >&2
      exit 1
    fi

    linked=0
    conflicts=0
    for d in "${SKILL_DIRS[@]}"; do
      actor="$(basename "$d")"
      link_name="$PREFIX-$actor"
      dst="$DST_ROOT/$link_name"

      if [[ -L "$dst" ]]; then
        link_target="$(readlink "$dst")"
        if [[ "$link_target" == "$d" ]]; then
          echo "already linked: $link_name -> $d"
          continue
        fi
        # A link at our name already pointing into this repo is one of ours
        # (a stale target — wrong/removed actor). Replace it so `link` is
        # idempotent and matches the "re-link to fix" hint from --status.
        if points_into_src "$link_target"; then
          rm -- "$dst"
          ln -s -- "$d" "$dst"
          echo "re-linked: $link_name -> $d (was -> $link_target)"
          linked=$((linked + 1))
          continue
        fi
        echo "error: $dst is a symlink to $link_target — refusing to overwrite" >&2
        echo "  remove manually if intended: rm -- '$dst'" >&2
        conflicts=$((conflicts + 1))
        continue
      fi

      if [[ -e "$dst" ]]; then
        echo "error: $dst exists and is not a symlink — refusing to overwrite" >&2
        echo "  back up and remove if intended: mv -- '$dst' '$dst.bak'" >&2
        conflicts=$((conflicts + 1))
        continue
      fi

      ln -s -- "$d" "$dst"
      echo "linked: $link_name -> $d"
      linked=$((linked + 1))
    done

    # Warn about the legacy whole-directory link, which buries skills too deep
    # for Claude Code to discover.
    while IFS=$'\t' read -r name target; do
      if [[ "$target" == "$SRC" ]]; then
        echo
        echo "warning: legacy whole-directory link found: $name -> $target" >&2
        echo "  Claude Code cannot discover skills through it. Remove it with --unlink." >&2
      fi
    done < <(owned_links)

    if [[ "$linked" -gt 0 ]]; then
      echo
      echo "Claude Code will now auto-discover these skills in any session."
      echo "Edit skills in the repo; changes take effect on next Claude session."
    fi

    if [[ "$conflicts" -gt 0 ]]; then
      echo >&2
      echo "error: $conflicts skill(s) could not be linked (see above)" >&2
      exit 1
    fi
    ;;

  unlink)
    removed=0
    while IFS=$'\t' read -r name target; do
      [[ -z "$name" ]] && continue
      rm -- "$DST_ROOT/$name"
      echo "unlinked: $name -> $target"
      removed=$((removed + 1))
    done < <(owned_links)

    if [[ "$removed" -eq 0 ]]; then
      echo "nothing to unlink: no links into $SRC found under $DST_ROOT"
    fi
    ;;
esac
