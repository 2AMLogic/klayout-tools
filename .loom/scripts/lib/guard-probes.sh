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
