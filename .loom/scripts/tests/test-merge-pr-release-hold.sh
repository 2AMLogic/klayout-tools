#!/usr/bin/env bash
# test-merge-pr-release-hold.sh - `merge-pr.sh <N> --release-hold` (#13517).
#
# The eligibility decision is `loom-daemon merge-pr release-hold` (Rust,
# loom-daemon/src/merge_pr/hold_release.rs); this suite drives the REAL verb
# and checks the merge-pr.sh wiring. Trusted-author filtering of the comments
# is merge-pr.sh's `_trusted_pr_comments`: an untrusted marker reaches the verb
# as ABSENT, which the "no marker" case below covers.
set -euo pipefail

TEST_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
HELPERS_DIR="$(cd "$TEST_DIR/.." && pwd)"
MERGE_PR_SRC="$HELPERS_DIR/merge-pr.sh"
# shellcheck source=lib/assert.sh
source "$TEST_DIR/lib/assert.sh"
# shellcheck source=lib/require-daemon-bin.sh
source "$TEST_DIR/lib/require-daemon-bin.sh"
loom_test_require_daemon_bin "$HELPERS_DIR" "merge-pr"

H=abcdef1234567890abcdef1234567890abcdef12
OLD=1111111222222233333334444444555555566666
LBL=$'loom:pr\nloom:blocked'
good="<!-- champion:hold-state head=$H -->
<!-- loom:verdict-sha sha=$H verdict=approved -->"

run() { # <labels> <comments> -> sets OUT, RC
  RC=0
  OUT="$(printf '%s\n' "$2" | "$LOOM_DAEMON_BIN" merge-pr release-hold --pr 9 --head-sha "$H" --operator alice --labels "$1" 2>/dev/null)" || RC=$?
}

run "$LBL" "$good"
assert_eq 0 "$RC" "happy path releases"
assert_contains "$OUT" "LOOM-HOLD-RELEASE-OK" "happy path prints the sentinel"
assert_contains "$OUT" "@alice" "audit comment names the operator"
assert_contains "$OUT" "champion:hold-released-by-operator head=$H" "audit comment carries the marker and head"

run "$LBL" "<!-- champion:hold-state head=$OLD -->
<!-- loom:verdict-sha sha=$H verdict=approved -->"
assert_eq 1 "$RC" "head moved since the hold refuses"
assert_contains "$OUT" "Nothing was written" "refusal says nothing was written"
# #14833: the stale-marker refusal names both SHAs and the recovery path.
assert_contains "$OUT" "hold-state head=$OLD" "refusal names the stale marker's head"
assert_contains "$OUT" "current head=$H" "refusal names the current head"
assert_contains "$OUT" "Rerun Champion on this PR" "refusal says to rerun Champion"
assert_contains "$OUT" "retry \`merge-pr.sh 9 --release-hold\`" "refusal says to retry --release-hold once the current hold is recorded"

run "$LBL" "<!-- champion:hold-state head=$H -->
<!-- loom:verdict-sha sha=$OLD verdict=approved -->"
assert_eq 1 "$RC" "head moved since the Judge approval refuses"

run "$LBL"$'\nloom:changes-requested' "$good"
assert_eq 1 "$RC" "an extra contradicting label refuses"

run "$LBL" "<!-- loom:verdict-sha sha=$H verdict=approved -->"
assert_eq 1 "$RC" "no hold-state marker refuses"

# #16486: the operator must be a plausible forge login. A gh error body that
# reached stdout (the fleet facade's 403 JSON) must never be recorded as the
# releasing operator.
run_op() { # <operator> -> sets OUT, RC
  RC=0
  OUT="$(printf '%s\n' "$good" | "$LOOM_DAEMON_BIN" merge-pr release-hold --pr 9 --head-sha "$H" --operator "$1" --labels "$LBL" 2>/dev/null)" || RC=$?
}
run_op '{"message":"Resource not accessible by integration","status":"403"}'
assert_eq 1 "$RC" "a JSON 403 body as the operator refuses"
assert_contains "$OUT" "forge login could not be read" "JSON operator refusal names the unreadable login"
assert_contains "$OUT" "Nothing was written" "JSON operator refusal says nothing was written"
run_op $'alice\n'
assert_eq 1 "$RC" "an operator with a trailing newline refuses"
run_op "app/loom"
assert_eq 1 "$RC" "a bot spelling as the operator refuses"
run_op "a-human"
assert_eq 0 "$RC" "a plain hyphenated login still releases"
assert_contains "$OUT" "@a-human" "audit comment names the hyphenated operator"

# #16486: _release_champion_hold drives the real verb with a gh whose failed
# `api user` prints an error body on stdout (as the fleet facade does) and exits
# non-zero. The release must refuse, in --dry-run and live alike.
HOLD_FN="$(grep '^_release_champion_hold() {' "$MERGE_PR_SRC")"
[[ -n "$HOLD_FN" ]] || { echo "FATAL: could not extract _release_champion_hold" >&2; exit 2; }
HOLD_OUT_FILE="$(mktemp)"
# shellcheck disable=SC2034  # the variables below are read by the eval'd _release_champion_hold
(
  eval "$HOLD_FN"
  gh() { echo '{"message":"Resource not accessible by integration","status":"403"}'; return 1; }
  _trusted_pr_comments() { printf '%s\n' "$good"; }
  _mp_daemon_roll_hint() { :; }
  warning() { echo "WARN: $*"; }
  error() { echo "ERROR: $*"; exit 1; }
  RELEASE_HOLD=true; PR_NUMBER=9; PR_HEAD_SHA="$H"; PR_LABELS="$LBL"; REPO_NWO=o/r
  DRY_RUN=true; _release_champion_hold
  DRY_RUN=false; _release_champion_hold
) >"$HOLD_OUT_FILE" 2>&1 && RC=0 || RC=$?
OUT="$(cat "$HOLD_OUT_FILE")"; rm -f "$HOLD_OUT_FILE"
assert_contains "$OUT" "[dry-run] Would BLOCK" "--dry-run blocks when gh api user fails with a body on stdout"
assert_not_contains "$OUT" "Would release" "--dry-run does not claim a release as the error body"
assert_eq 1 "$RC" "live --release-hold errors when gh api user fails with a body on stdout"
assert_contains "$OUT" "ERROR: Merge blocked: --release-hold refused" "live refusal is the fail-closed message"

# merge-pr.sh wiring: flag parsed, verb invoked, bare refusal names the flag.
assert_contains "$(cat "$MERGE_PR_SRC")" "--release-hold) RELEASE_HOLD=true" "script parses --release-hold"
assert_contains "$(cat "$MERGE_PR_SRC")" "merge-pr release-hold" "script calls the release-hold verb"
bare="$("$LOOM_DAEMON_BIN" merge-pr verdict-contradiction --pr 9 --head-sha "$H" --labels "$LBL" || true)"
assert_contains "$bare" "merge-pr.sh 9 --release-hold" "bare refusal on the hold shape names --release-hold"

echo ""
echo "Results: $TESTS_PASSED/$TESTS_RUN passed, $TESTS_FAILED failed"
[[ $TESTS_FAILED -eq 0 ]]
