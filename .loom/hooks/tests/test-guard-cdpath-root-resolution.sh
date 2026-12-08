#!/usr/bin/env bash
# Test suite for CDPATH-safe root resolution in the Loom guard hooks (#16873).
#
# Usage: ./defaults/hooks/tests/test-guard-cdpath-root-resolution.sh
# Exit 0 = all pass, 1 = one or more failures.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(CDPATH='' cd -- "$SCRIPT_DIR/../../.." && pwd)"

HOOKS_DIR="$REPO_ROOT/.loom/hooks"
[[ -d "$HOOKS_DIR" ]] || HOOKS_DIR="$REPO_ROOT/defaults/hooks"
LIB_DIR="$REPO_ROOT/.loom/scripts/lib"
[[ -d "$LIB_DIR" ]] || LIB_DIR="$REPO_ROOT/defaults/scripts/lib"
WRAPPER="$REPO_ROOT/.loom/scripts/claude-wrapper.sh"
[[ -f "$WRAPPER" ]] || WRAPPER="$REPO_ROOT/defaults/scripts/claude-wrapper.sh"

PASS=0
FAIL=0

RED='\033[0;31m'
GREEN='\033[0;32m'
NC='\033[0m'

pass() { PASS=$((PASS + 1)); printf "${GREEN}PASS${NC} %s\n" "$1"; }
fail() { FAIL=$((FAIL + 1)); printf "${RED}FAIL${NC} %s\n" "$1"; }

TMPROOT="$(mktemp -d 2>/dev/null || mktemp -d -t loom-cdpath)"
DECOY="$(mktemp -d 2>/dev/null || mktemp -d -t loom-cdpath-decoy)"
SANDBOX_HOME="$(mktemp -d 2>/dev/null || mktemp -d -t loom-cdpath-home)"
SANDBOX_TMP="$(mktemp -d 2>/dev/null || mktemp -d -t loom-cdpath-tmp)"
trap 'rm -rf "$TMPROOT" "$DECOY" "$SANDBOX_HOME" "$SANDBOX_TMP"' EXIT
TMPROOT="$(cd "$TMPROOT" && pwd -P)"
DECOY="$(cd "$DECOY" && pwd -P)"
SANDBOX_HOME="$(cd "$SANDBOX_HOME" && pwd -P)"
SANDBOX_TMP="$(cd "$SANDBOX_TMP" && pwd -P)"

git -C "$TMPROOT" init -q >/dev/null 2>&1
git -C "$TMPROOT" -c user.email=guard-test@loom -c user.name=guard-test \
    commit -q --allow-empty -m "cdpath fixture" >/dev/null 2>&1
git -C "$TMPROOT" worktree add -q "$TMPROOT/.loom/worktrees/issue-1" \
    -b feature/issue-1 >/dev/null 2>&1
WT="$TMPROOT/.loom/worktrees/issue-1"
mkdir -p "$WT/src" "$TMPROOT/.loom/hooks" "$TMPROOT/.loom/scripts/lib"
: > "$WT/.loom-managed"
mkdir -p "$DECOY/.git"

for _h in guard-destructive-generic.sh guard-worktree-paths.sh hook-wiring.sh; do
    cp "$HOOKS_DIR/$_h" "$TMPROOT/.loom/hooks/$_h"
    chmod +x "$TMPROOT/.loom/hooks/$_h"
done
for _l in config-resolver.sh canonical-path.sh installed-file-guard.sh repo-root.sh; do
    cp "$LIB_DIR/$_l" "$TMPROOT/.loom/scripts/lib/$_l"
done

run_guard() {
    local hook="$1" payload="$2" cdpath="$3" out="" rc=0
    out=$(cd "$TMPROOT" && printf '%s' "$payload" \
        | env -i PATH="$PATH" HOME="$SANDBOX_HOME" TMPDIR="$SANDBOX_TMP" CDPATH="$cdpath" bash "$hook" 2>/dev/null) || rc=$?
    printf '%s|%s' "$rc" "$out"
}

run_wiring() {
    local payload="$1" cdpath="$2" out="" rc=0
    out=$(cd "$TMPROOT" && printf '%s' "$payload" \
        | env -i PATH="$PATH" HOME="$SANDBOX_HOME" TMPDIR="$SANDBOX_TMP" CDPATH="$cdpath" \
            bash "$TMPROOT/.loom/hooks/hook-wiring.sh" PreToolUse guard-destructive-generic.sh 2>/dev/null) || rc=$?
    printf '%s|%s' "$rc" "$out"
}

edit_write_input() {
    jq -n --arg fp "$1" --arg cwd "$2" '{tool_input: {file_path: $fp}, cwd: $cwd}'
}

bash_input() {
    jq -n --arg cmd "$1" --arg cwd "$2" '{tool_name: "Bash", tool_input: {command: $cmd}, cwd: $cwd}'
}

decision_of() {
    local d
    d="$(printf '%s' "$1" | jq -r '.hookSpecificOutput.permissionDecision // empty' 2>/dev/null || true)"
    [[ -n "$d" ]] || d="allow"
    printf '%s' "$d"
}

assert_decision() {
    local want="$1" desc="$2" result="$3" reason_re="${4:-}" rc out got reason
    rc="${result%%|*}"
    out="${result#*|}"
    got="$(decision_of "$out")"
    reason="$(printf '%s' "$out" | jq -r '.hookSpecificOutput.permissionDecisionReason // empty' 2>/dev/null || true)"
    if [[ "$rc" != "0" || "$got" != "$want" ]]; then
        fail "$desc (expected $want, got exit=$rc decision=$got output=${out:0:300})"
    elif [[ -n "$reason_re" && ! "$reason" =~ $reason_re ]]; then
        # A deny for an unrelated internal error (e.g. masker-failed) is not confinement.
        fail "$desc (decision $got but reason does not match /$reason_re/: ${reason:0:300})"
    else
        pass "$desc"
    fi
}

EDITS="$TMPROOT/.loom/hooks/guard-worktree-paths.sh"
BASHES="$TMPROOT/.loom/hooks/guard-destructive-generic.sh"
MAIN_TARGET="$TMPROOT/notes.md"

echo "=== CDPATH-safe guard root resolution (#16873) ==="
echo ""

probe="$(cd "$TMPROOT" && CDPATH="$DECOY" bash -c 'cd ".git/.." && pwd' 2>/dev/null || true)"
if [[ "$probe" == "$DECOY"$'\n'"$DECOY" ]]; then
    pass "fixture: bash consults CDPATH for a bare cd \".git/..\" (only ./x and ../x are exempt) and echoes the directory it landed in"
else
    fail "fixture: bash consults CDPATH for a bare cd \".git/..\" (only ./x and ../x are exempt) and echoes the directory it landed in (got: $probe)"
fi

echo ""
echo "--- Edit/Write confinement (guard-worktree-paths.sh, cwd at the main checkout top level) ---"
assert_decision deny "control: Edit/Write into the main checkout denies (no CDPATH)" \
    "$(run_guard "$EDITS" "$(edit_write_input "$MAIN_TARGET" "$TMPROOT")" "")" \
    "resolves to the main repository checkout"
assert_decision deny "CDPATH: Edit/Write into the main checkout still denies" \
    "$(run_guard "$EDITS" "$(edit_write_input "$MAIN_TARGET" "$TMPROOT")" "$DECOY")" \
    "resolves to the main repository checkout"

echo ""
echo "--- Bash-tool write confinement (guard-destructive-generic.sh) ---"
assert_decision deny "control: Bash redirect into the main checkout denies (no CDPATH)" \
    "$(run_guard "$BASHES" "$(bash_input "echo x > $MAIN_TARGET" "$TMPROOT")" "")" \
    "resolves to the main repository checkout"
assert_decision deny "CDPATH: Bash redirect into the main checkout still denies" \
    "$(run_guard "$BASHES" "$(bash_input "echo x > $MAIN_TARGET" "$TMPROOT")" "$DECOY")" \
    "resolves to the main repository checkout"

echo ""
echo "--- stash-stack scope (guard-destructive-generic.sh) ---"
assert_decision ask "control: git stash pop in the main checkout asks (no CDPATH)" \
    "$(run_guard "$BASHES" "$(bash_input "git stash pop" "$TMPROOT")" "")" \
    "MAIN checkout"
assert_decision ask "CDPATH: git stash pop in the main checkout still asks" \
    "$(run_guard "$BASHES" "$(bash_input "git stash pop" "$TMPROOT")" "$DECOY")" \
    "MAIN checkout"

echo ""
echo "--- hook launcher (hook-wiring.sh): a redirected ROOT is a silent exit 0, i.e. every wired guard skipped ---"
assert_decision deny "control: hook-wiring.sh reaches the guard and denies (no CDPATH)" \
    "$(run_wiring "$(bash_input "echo x > $MAIN_TARGET" "$TMPROOT")" "")" \
    "resolves to the main repository checkout"
assert_decision deny "CDPATH: hook-wiring.sh still reaches the guard and denies (no silent exit 0)" \
    "$(run_wiring "$(bash_input "echo x > $MAIN_TARGET" "$TMPROOT")" "$DECOY")" \
    "resolves to the main repository checkout"

echo ""
echo "--- no over-blocking ---"
assert_decision allow "CDPATH: Edit/Write inside the managed worktree still allows" \
    "$(run_guard "$EDITS" "$(edit_write_input "$WT/src/new.rs" "$TMPROOT")" "$DECOY")"
assert_decision allow "CDPATH: Bash redirect inside the managed worktree still allows" \
    "$(run_guard "$BASHES" "$(bash_input "echo x > $WT/src/f.sh" "$TMPROOT")" "$DECOY")"

echo ""
echo "--- source contract: every quoted parent-relative cd in the shipped hooks clears CDPATH (prose excepted) ---"
static_files=()
for _f in "$HOOKS_DIR"/*.sh "$REPO_ROOT/defaults/hooks"/*.template "$WRAPPER"; do
    [[ -f "$_f" ]] && static_files+=("${_f#"$REPO_ROOT/"}")
done
static_bad=""
if [[ "${#static_files[@]}" -gt 0 ]]; then
    static_bad="$(cd "$REPO_ROOT" && grep -nE 'cd +(-- +)?"[^"]*\.\.' "${static_files[@]}" 2>/dev/null \
        | grep -v 'CDPATH=' | grep -vE '^[^:]+:[0-9]+:[[:space:]]*#' || true)"
fi
if [[ "${#static_files[@]}" -eq 0 ]]; then
    fail "source: no hook sources found under $HOOKS_DIR (discovery broke; not a pass)"
elif [[ -z "$static_bad" ]]; then
    pass "source: every quoted parent-relative cd in the hook sources clears CDPATH (${#static_files[@]} files scanned)"
else
    fail "source: every quoted parent-relative cd in the hook sources clears CDPATH; offending lines:
$static_bad"
fi

echo ""
if [[ "$FAIL" -eq 0 ]]; then
    printf "${GREEN}All %d tests passed${NC}\n" "$PASS"
    exit 0
fi
printf "${RED}%d failed, %d passed${NC}\n" "$FAIL" "$PASS"
exit 1
