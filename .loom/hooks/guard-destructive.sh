#!/usr/bin/env bash
# The canonical probe definition lives in defaults/hooks/guard-destructive.sh.
# Refresh the source-only library after changing the block (#17473):
#   sed '/^# End of shared canonical guard probes[.]$/q' defaults/hooks/guard-destructive.sh > defaults/scripts/lib/guard-probes.sh

# Fixed strings checked in order. Every marker is required. The search/jq
# capability has two markers because either flag family can be masked alone.
LOOM_CANONICAL_GUARD_MARKERS=(
    # Version marker for the Repo Skills curl-pipe false-positive fix (#4041).
    'repo#29'
    # Decision tag for Loom's Bash write-confinement check (#4894).
    'worktree-write-confinement'
    # Regex alternations used by the gh search and jq argument masking fix
    # (#5916). Both must match to cover both kinds of quoted flag values.
    '--comment|--search'
    '--arg|--argjson'
    # Stable tag for the hard deny on a literal @path in gh comment bodies
    # (#5974). The related comment/edit checks ship with the same rule family.
    'gh-comment-body-literal-at'
)

_canonical_guard_compatible() {
    local guard="$1" marker
    [[ -n "$guard" && -r "$guard" ]] || return 1
    for marker in "${LOOM_CANONICAL_GUARD_MARKERS[@]}"; do
        grep -qF -- "$marker" "$guard" 2>/dev/null || return 1
    done
    return 0
}

# When sourced from the extracted library, verify an incoming dispatcher
# carries these exact rules without executing any of its code.
_guard_dispatcher_matches_probes() {
    [[ -f "$1" && -r "$1" ]] &&
        cmp -s "${BASH_SOURCE[0]}" <(sed '/^# End of shared canonical guard probes[.]$/q' "$1")
}
# End of shared canonical guard probes.

# Preserve the predicate-only interface for installers from earlier revisions.
if [[ "${BASH_SOURCE[0]}" != "$0" ]]; then
    return 0
fi

# Fail-open: any unexpected error resolves to allow (exit 0), never breaks the
# tool call or wedges Claude Code in a retry loop.
trap 'exit 0' ERR

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd 2>/dev/null || echo ".")"

# Resolve the consuming repo's root, so CANONICAL_GUARD (below) points at the
# right `.claude/skills/repo/hooks/...` regardless of WHERE this dispatcher
# itself lives. One rule, in lib/repo-root.sh (#16397):
#
#   - $LOOM_PROJECT_ROOT, when the hook wiring resolved it. Both wirings pass
#     it: the project-level settings.json entry / hook-wiring.sh, and the
#     user-scope wrapper (provision-hooks.sh, Epic #3835 Phase 5, #4262) that
#     runs this dispatcher from the shared checkout for a consuming repo.
#   - else the cwd's git root.
#
# Never SCRIPT_DIR/../..: that is the repo root only for a project-level
# copy-mode install — the shared checkout for machine-level wiring, and the
# Loom payload for a linked install. With no root at all (not a git checkout,
# no env), the cwd is the best remaining guess for the consuming repo.
#
# VENDORED_GUARD is always a SCRIPT_DIR-relative sibling — correct in every
# layout, since guard-destructive-generic.sh ships alongside this dispatcher.
# shellcheck source=/dev/null
source "$SCRIPT_DIR/../scripts/lib/repo-root.sh" 2>/dev/null || true
CANONICAL_ROOT="$(_find_guard_root 2>/dev/null || echo "${LOOM_PROJECT_ROOT:-$PWD}")"
CANONICAL_GUARD="$CANONICAL_ROOT/.claude/skills/repo/hooks/guard-destructive.sh"
# Vendored copy of the canonical guard, shipped by Loom for standalone repos.
VENDORED_GUARD="$SCRIPT_DIR/guard-destructive-generic.sh"

# The readability check in the predicate keeps standalone Loom repos on the
# no-grep path (#3687).
if _canonical_guard_compatible "$CANONICAL_GUARD"; then
    exec bash "$CANONICAL_GUARD"
fi

if [[ -r "$VENDORED_GUARD" ]]; then
    exec bash "$VENDORED_GUARD"
fi

# Neither guard is available — allow (fail-open).
exit 0
