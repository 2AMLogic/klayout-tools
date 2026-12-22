#!/usr/bin/env bash
# test-champion-capped-hold-routing.sh - #11905: the Capped-PR Recovery Pass
# routes a Champion-held PR at the Doctor-cycle cap to the operator inbox.
#
# Extract-and-execute (#7979): the SHIPPED bash block that follows "Route it
# to the operator inbox once" in champion-pr-merge.md is run with `gh`,
# `$GH_READ` and `post-comment.sh` stubbed. It must post the
# marker-guarded recommendation and add `loom:operator` once, never touch
# `loom:blocked`, and do nothing when the marker already stands (a human may
# have removed `loom:operator` since; only a human removes it).
#
# Hermetic: no network, no forge, no tokens.
#
# Usage:
#   ./.loom/scripts/tests/test-champion-capped-hold-routing.sh

# SC2016: backticks in the asserted literals are Markdown, not expansions.
# shellcheck disable=SC2016

set -eEuo pipefail

TEST_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SCRIPTS_DIR="$(cd "$TEST_DIR/.." && pwd)"
if [[ -d "$SCRIPTS_DIR/../../.claude/commands/loom" ]]; then
    PROMPT_DIR="$(cd "$SCRIPTS_DIR/../../.claude/commands/loom" && pwd)"
else
    PROMPT_DIR="$(cd "$SCRIPTS_DIR/../.claude/commands/loom" && pwd)"
fi
CHAMPION_MD="$PROMPT_DIR/champion-pr-merge.md"

TESTS_RUN=0
TESTS_FAILED=0
pass() { TESTS_RUN=$((TESTS_RUN + 1)); echo "  PASS: $1"; }
fail() { TESTS_RUN=$((TESTS_RUN + 1)); TESTS_FAILED=$((TESTS_FAILED + 1)); echo "  FAIL: $1"; }
assert_contains() {
    if grep -qF -- "$2" <<<"$1"; then pass "$3"; else fail "$3 (missing '$2' in: $1)"; fi
}
assert_lacks() {
    if grep -qF -- "$2" <<<"$1"; then fail "$3 (unexpected '$2' in: $1)"; else pass "$3"; fi
}

BLOCK=$(awk '
    /Route it to the operator inbox once/ { armed = 1; next }
    armed && /^```bash/ { inside = 1; next }
    inside && /^```/ { exit }
    inside { print }
' "$CHAMPION_MD")

echo "Test 1: the shipped block exists and is marker-guarded"
if [[ -n "$BLOCK" ]]; then pass "block extracted"; else fail "block not found in $CHAMPION_MD"; fi
assert_contains "$BLOCK" '<!-- champion:capped-hold-recommendation -->' "guarded by the recommendation marker"
assert_contains "$BLOCK" '--add-label "loom:operator"' "adds loom:operator"
assert_lacks "$BLOCK" '--remove-label' "never removes a label"

trap 'echo "fixture setup failed at line $LINENO ($BASH_COMMAND)" >&2' ERR
WORK=$(mktemp -d)
[[ -n "$WORK" && -d "$WORK" ]]
WORK=$(cd -- "$WORK" && pwd -P)
trap 'rm -rf "$WORK"' EXIT
mkdir -p "$WORK/bin" "$WORK/.loom/scripts" "$WORK/home" "$WORK/gh-config"

# chmod alone can succeed on a noexec mount. Launch each mock by its exact path.
write_mock() {
    local path=$1
    {
        printf '%s\n' '#!/bin/sh' '[ "$1" != --probe ] || exit 0'
        cat
    } >"$path"
    chmod +x "$path"
    "$path" --probe
}
write_mock "$WORK/bin/gh" <<'EOF'
echo "gh $*" >>"$CALLS"
EOF
write_mock "$WORK/.loom/scripts/post-comment.sh" <<'EOF'
echo "post-comment $1 $2" >>"$CALLS"
printf '%s\n' "$4" >"$BODY_FILE"
EOF
write_mock "$WORK/bin/gh-read" <<'EOF'
echo "$MARKER_STANDS"
EOF
write_mock "$WORK/bin/loom-daemon" <<'EOF'
[ "$*" = "champion-hold capped-recovery --pr 42" ] && [ "$TEST_RECOVERY" != unreadable ] || exit 3
echo "$TEST_RECOVERY"
EOF
trap - ERR

# The shipped blocks use only shell builtins and these four mocks. Give them
# a fresh shell with no host credentials, exported functions, or fallback PATH.
CALLS="$WORK/calls.log"
run_block() (
    cd "$WORK"
    : >"$CALLS"
    : >"$WORK/body.txt"
    env -i HOME="$WORK/home" GH_CONFIG_DIR="$WORK/gh-config" PATH="$WORK/bin" \
        CALLS="$CALLS" BODY_FILE="$WORK/body.txt" GH_READ="$WORK/bin/gh-read" \
        PR_NUMBER=42 PRIOR_GRANTS=0 "${@:2}" "$BASH" -uo pipefail -c "$1"
)

echo "Test 2: first pass posts the recommendation, then routes to the inbox"
run_block "$BLOCK" MARKER_STANDS=false
OUT=$(cat "$CALLS")
assert_contains "$OUT" "post-comment 42 --pr" "posts one comment"
assert_contains "$OUT" 'gh pr edit 42 --add-label loom:operator' "adds loom:operator"
BODY=$(cat "$WORK/body.txt")
if [[ "$BODY" == "<!-- champion:capped-hold-recommendation -->"* ]]; then
    pass "the comment opens with the marker"
else
    fail "the comment must open with the marker: $BODY"
fi
assert_contains "$BODY" 'remove both `loom:blocked` and `loom:operator` to release the hold' "names the release"
assert_contains "$BODY" '`<!-- loom:doctor-cycle-grant head=<sha> -->`' "names the scoped grant marker"
FIRST=$(head -n 1 <<<"$OUT")
if [[ "$FIRST" == "gh pr edit 42 --add-label loom:operator" ]]; then
    pass "the label goes on before the comment (a failed label write leaves no marker)"
else
    fail "loom:operator must be added first, got: $FIRST"
fi
assert_lacks "$OUT" "loom:blocked" "never edits loom:blocked"

echo "Test 3: the marker stands -> no comment, no label (idempotent)"
run_block "$BLOCK" MARKER_STANDS=true
OUT=$(cat "$CALLS")
if [[ -z "$OUT" ]]; then pass "no forge writes"; else fail "expected no writes, got: $OUT"; fi

echo "Test 4: the forward-progress exception respects the operator cycle"
RECOVERY_BLOCK=$(awk '
    /^### Step 4a: Outcome — grant another Doctor cycle/ { armed=1; next }
    armed && /^```bash/ { inside=1; next }
    inside && /^```/ { exit }
    inside && !/^PR_NUMBER=<number>/ { print }
' "$CHAMPION_MD")
for result in parked unreadable eligible; do
    run_block "$RECOVERY_BLOCK" TEST_RECOVERY="$result"
    if [[ "$result" == eligible ]]; then
        assert_contains "$(cat "$CALLS")" 'gh pr edit 42 --remove-label loom:blocked' "ordinary capped recovery can proceed"
    elif [[ -s "$CALLS" ]]; then
        fail "$result must leave the sweep cap in place"
    else
        pass "$result preserves the park"
    fi
done

echo "Test 5: docs agree"
LSM="$PROMPT_DIR/../../../docs/label-state-machine.md"
[[ -f "$LSM" ]] || LSM="$SCRIPTS_DIR/../docs/label-state-machine.md"
if grep -qF '(the inbox, #11905)' "$LSM" 2>/dev/null; then
    pass "label-state-machine.md names the inbox routing"
else
    fail "label-state-machine.md must name the inbox routing ($LSM)"
fi

echo
echo "$TESTS_RUN tests, $TESTS_FAILED failed"
[[ "$TESTS_FAILED" -eq 0 ]]
