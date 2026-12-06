#!/usr/bin/env bash
# test-guide-work-plan-receipt.sh - Regression test for issue #14204
#
# update_work_plan() reported its outcome only through `echo` + exit status
# (1 = current / debounced / provenance-refused, 0 = spliced), and the docs-PR
# body was a fixed heredoc claiming
# "WORK_PLAN.md: Regenerated backlog snapshot from current GitHub label
# state" no matter what had actually happened. A debounced or
# provenance-refused tick therefore filed PRs whose body asserted a
# regeneration that never occurred, and any "unchanged / matches live
# labels" claim in a docs PR was free text written by the LLM with no
# machine-recorded receipt to contradict it.
#
# The #14204 fix makes the outcome machine-recorded:
#   - update_work_plan() classifies each of its return points into the global
#     WORK_PLAN_RECEIPT (`written` / `current` /
#     `debounced (elapsed <X>s < window <Y>s)` / `provenance-refused` /
#     `write-failed`), and fingerprints the rendered body into
#     WORK_PLAN_RENDER_HASH (first 12 hex of its sha256).
#   - The tick initializes WORK_PLAN_RECEIPT="NOT RUN" before calling, so a
#     tick that never reached the function is visible rather than silent.
#   - Step 5 is one command, `loom-daemon guide create-docs-pr` (#15851). The
#     verb renders the receipt file's values as the PR body's
#     `- **WORK_PLAN check**: <receipt> (render-hash <hash>, <UTC time>)`
#     line — the body's ONLY plan-status claim — replacing the fixed bullet.
#     Until #15851 that splice lived in a 274-line inline bash function that
#     the Codex runtime read as a spec and hand-wrote around, so the line
#     never reached its PRs.
#
# Verifies that:
#   1. guide.md's update_work_plan() sets WORK_PLAN_RECEIPT at each of its
#      outcome branches and computes the render hash.
#   2. The NOT RUN default exists (documented tick initialization), and a
#      tick with no receipt file renders NOT RUN / none.
#   3. Step 5 names the verb, guide.md carries no inline create_docs_pr() or
#      `gh pr create` to hand-write around, and THE VERB, executed against a
#      stub gh, hands `gh pr create` a body with the template, exactly one
#      receipt line and the footer — for a written, a debounced and a
#      never-run tick.
#   4. The role text carries the no-free-text rule (Step 5 prose + the
#      phase's Constraints list).
#   5. THE RECEIPTS, executed rather than grepped: the exact assignment and
#      verb-call lines extracted VERBATIM from guide.md, evaluated in a sandbox
#      against fixture values, produce each classification. Since #15219 the
#      receipt file is owned by `loom-daemon guide work-plan-receipt`, which
#      this suite runs for real from the pinned binary.
#   6. The render-hash line computes the real sha256 prefix of the body.
#   7. The generated SKILL.md mirror is in sync (#14204).
#
# Needs a BUILT loom-daemon (lib/require-daemon-bin.sh): since #15851 the
# body under test is produced by the binary, so this suite is wired in the
# "Native Port Suites" CI job and FAILS, never skips, without one.
#
# Hermetic apart from that binary: greps + sandboxed eval of extracted lines
# + a stub gh and stub lock/telemetry scripts. No forge, network, or real
# `gh` calls.

set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SCRIPTS_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/../../.." && pwd)"
# guide.md is shipped (installed at .claude/commands/loom/guide-documents.md), so
# resolve it the way each layout actually lays it out: the installed path
# first (consumer repos, and Loom's own dogfooded checkout), falling back
# to the defaults/ source-tree path (a bare source checkout with no
# .claude/commands/loom/ copy yet). See issue #6194 / #6241.
if [[ -f "$REPO_ROOT/.claude/commands/loom/guide-documents.md" ]]; then
    GUIDE_MD="$REPO_ROOT/.claude/commands/loom/guide-documents.md"
else
    GUIDE_MD="$REPO_ROOT/defaults/.claude/commands/loom/guide-documents.md"
fi

source "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/lib/assert.sh"

# Local assert_eq kept: takes (actual, expected, msg); shared assert_eq is (expected, actual, msg).
assert_eq() {
    local actual="$1" expected="$2" msg="$3"
    if [[ "$actual" == "$expected" ]]; then pass "$msg"; else fail "$msg (got '$actual', expected '$expected')"; fi
}

if [[ ! -f "$GUIDE_MD" ]]; then
    echo -e "${RED}FATAL${NC}: guide.md not found at $GUIDE_MD"
    exit 1
fi

# ---------------------------------------------------------------------------
# The binary under test: Step 5's verb is what renders the PR body.
# ---------------------------------------------------------------------------
# shellcheck source=lib/require-daemon-bin.sh
source "$SCRIPT_DIR/lib/require-daemon-bin.sh"
# shellcheck source=lib/guide-docs-pr-fixture.sh
source "$SCRIPT_DIR/lib/guide-docs-pr-fixture.sh"
loom_test_guide_docs_pr_daemon "$SCRIPTS_DIR"

SANDBOX="$(mktemp -d)"
trap 'rm -rf "$SANDBOX"' EXIT

# ---------------------------------------------------------------------------
# Test 1: update_work_plan() records a receipt at each of its outcomes
# ---------------------------------------------------------------------------
echo "Test 1: update_work_plan() sets WORK_PLAN_RECEIPT at every outcome branch"

UWP_BODY="$(awk '/^update_work_plan\(\) \{/{flag=1} flag{print} /^\}/{if(flag){exit}}' "$GUIDE_MD")"
if [[ -n "$UWP_BODY" ]]; then
    pass "extracted update_work_plan() from guide.md"
else
    fail "could not extract update_work_plan() from guide.md"
fi

assert_contains "$UWP_BODY" 'record_work_plan_receipt "current"' \
    "the no-change fast path records receipt 'current'"
assert_contains "$UWP_BODY" 'record_work_plan_receipt "debounced (elapsed ${elapsed}s < window ${debounce_secs}s)"' \
    "the debounce suppression records receipt 'debounced' with elapsed vs window figures"
assert_contains "$UWP_BODY" 'record_work_plan_receipt "provenance-refused"' \
    "the provenance gate records receipt 'provenance-refused'"
assert_contains "$UWP_BODY" 'record_work_plan_receipt "written"' \
    "the successful splice records receipt 'written'"
assert_contains "$UWP_BODY" 'record_work_plan_receipt "write-failed"' \
    "a failed splice records receipt 'write-failed' instead of leaving a stale value"
assert_contains "$UWP_BODY" 'WORK_PLAN_RENDER_HASH="$(printf' \
    "update_work_plan() fingerprints the rendered body into WORK_PLAN_RENDER_HASH"
assert_contains "$UWP_BODY" 'cut -c1-12' \
    "the render hash is truncated to its first 12 hex characters"

# The receipt variables must NOT be declared local — the Step 5 verb cannot
# see shell state, but the same-call echo of the outcome still relies on them.
if grep -q 'local WORK_PLAN_RECEIPT\|local WORK_PLAN_RENDER_HASH' <<<"$UWP_BODY"; then
    fail "WORK_PLAN_RECEIPT/WORK_PLAN_RENDER_HASH must not be local to update_work_plan()"
else
    pass "WORK_PLAN_RECEIPT/WORK_PLAN_RENDER_HASH are globals (not declared local)"
fi

# ---------------------------------------------------------------------------
# Test 2: the NOT RUN default — a tick that never ran the check is visible
# ---------------------------------------------------------------------------
echo ""
echo "Test 2: WORK_PLAN_RECEIPT defaults to NOT RUN before the check runs"

assert_grep 'WORK_PLAN_RECEIPT="NOT RUN"' "$GUIDE_MD" \
    "the tick is documented to initialize WORK_PLAN_RECEIPT to NOT RUN before calling update_work_plan()"

# ---------------------------------------------------------------------------
# Test 3: Step 5 is the verb, and the verb renders the receipt line
# ---------------------------------------------------------------------------
echo ""
echo "Test 3: Step 5 hands the commit and the PR body to loom-daemon guide create-docs-pr"

STEP5="$(awk '/^### Step 5: Create Bundled Docs PR$/{f=1} /^### Document Maintenance Summary$/{f=0} f' "$GUIDE_MD")"
if [[ -n "$STEP5" ]]; then
    pass "extracted the Step 5 section from guide.md"
else
    fail "could not extract the Step 5 section from guide.md"
fi
assert_contains "$STEP5" 'loom-daemon guide create-docs-pr --docs-worktree "$DOCS_WT"' \
    "Step 5's code block runs the verb with the literal docs-worktree path"
assert_grep 'Never hand-write the commit or the `gh pr create` call' "$GUIDE_MD" \
    "Step 5 says not to hand-write the commit or gh pr create"
assert_not_contains "$GUIDE_MD" 'create_docs_pr() {' \
    "the inline create_docs_pr() function is gone from guide.md (#15851)"
assert_not_contains "$GUIDE_MD" '&& gh pr create' \
    "guide.md carries no inline gh pr create call to hand-write around"
# Only the fenced code, not the prose that describes what the verb avoids.
STEP5_CODE="$(awk '/^### Step 5: Create Bundled Docs PR$/{f=1} /^### Document Maintenance Summary$/{f=0} f && /^```bash[[:space:]]*$/{c=1; next} c && /^```[[:space:]]*$/{c=0; next} c' "$GUIDE_MD")"
assert_not_contains "$STEP5_CODE" 'add -A' \
    "Step 5's code never blanket-stages"
assert_not_contains "$STEP5_CODE" 'git ' \
    "Step 5's code runs no git command itself: the verb stages, commits and pushes"

# ---------------------------------------------------------------------------
# Test 3b: THE VERB, executed — the body handed to `gh pr create`
# ---------------------------------------------------------------------------
echo ""
echo "Test 3b: the verb, executed against a stub gh, renders the receipt line (#14204)"

RECEIPT_LINE_RE='^- \*\*WORK_PLAN check\*\*: '
# The #14176 adjacency the docs-only fast-path suite greps a PR body for.
CLOSING_ADJACENCY_RE='(close[sd]?|fix(es|ed)?|resolve[sd]?) #[0-9]'

tick() { # tick <n>: a fresh fixture whose tick edited WORK_LOG.md; runs the verb
    guide_docs_pr_fixture "$SANDBOX/tick-$1"
    printf '# Work Log\n\n### 2026-10-01\n\n- **PR #9**: recent\n- **PR #10**: newer\n' > "$GDP_WT/WORK_LOG.md"
}

assert_body_shape() { # assert_body_shape <label>
    local body; body="$(guide_docs_pr_body)"
    assert_eq "$(head -n 1 <<<"$body")" '<!-- loom:docs-only-fast-path -->' "$1: the fast-path marker is the first line"
    assert_eq "$(tail -n 1 <<<"$body")" '*Automated by Guide role - document maintenance phase*' "$1: the footer is the last line"
    local section
    for section in '## Summary' '### Changes' '### Context'; do
        assert_contains "$body" "$section" "$1: the body carries '$section'"
    done
    assert_eq "$(grep -cE "$RECEIPT_LINE_RE" <<<"$body")" "1" "$1: exactly one WORK_PLAN check line"
    assert_not_contains "$body" '@@WORK_PLAN_RECEIPT_LINE@@' "$1: the placeholder is fully consumed"
    assert_not_contains "$body" '**WORK_PLAN.md**: Regenerated backlog snapshot from current GitHub label state' \
        "$1: the old free-text 'Regenerated backlog snapshot' bullet is gone"
    if grep -Eq "$CLOSING_ADJACENCY_RE" <<<"$body"; then
        fail "$1: the body puts a closing keyword next to an issue reference (#14176)"
    else
        pass "$1: the body is free of closing-keyword adjacency (#14176)"
    fi
    assert_eq "$(grep -cE "$RECEIPT_LINE_RE"'.+ \(render-hash ([0-9a-f]{12}|none), [0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z\)$' <<<"$body")" "1" \
        "$1: the line reads '<receipt> (render-hash <12hex>|none, <UTC Z>)'"
}

# 3b-a. THE NEVER-CALLED TICK: no receipt file at all — the line must read
# NOT RUN / none, visible rather than silent.
tick a
guide_docs_pr_run
assert_eq "$GDP_RC" "0" "3b-a: a tick with a delta exits 0"
assert_body_shape "3b-a"
assert_contains "$(guide_docs_pr_body)" '- **WORK_PLAN check**: NOT RUN (render-hash none, ' \
    "3b-a: a tick that never called update_work_plan() renders 'NOT RUN (render-hash none, ...)'"
assert_eq "$(git -C "$GDP_WT" log -1 --format=%s)" 'docs: update WORK_LOG, WORK_PLAN, and README' \
    "3b-a: the commit subject is the verb's, not hand-written"
CALLS="$(cat "$GDP_CALLS")"
assert_contains "$CALLS" '--title docs: Guide document maintenance update --label loom:review-requested --body <body:' \
    "3b-a: gh pr create receives the title, the label and the body"

# 3b-b. (#14259) SEPARATE PROCESSES: Step 3 records the receipt in one
# process (the real receipt verb), Step 5 renders it in another.
tick b
"$LOOM_DAEMON_SELF_BIN" guide work-plan-receipt record --docs-worktree "$GDP_WT" \
    --outcome written --render-hash 6c47a827e98f
guide_docs_pr_run
assert_eq "$GDP_RC" "0" "3b-b: the tick exits 0"
assert_body_shape "3b-b"
assert_contains "$(guide_docs_pr_body)" '- **WORK_PLAN check**: written (render-hash 6c47a827e98f, ' \
    "3b-b: a receipt recorded by another process is rendered as 'written (render-hash <hash>, ...)'"
assert_eq "$(git -C "$GDP_WT" show --name-only --format= HEAD)" 'WORK_LOG.md' \
    "3b-b: the receipt file is never staged (staging is by exact path)"
assert_eq "$(grep -c 'lock:release' "$GDP_CALLS")" "1" "3b-b: the verb released the docs-guide lock exactly once"
assert_eq "yes" "$(awk '/^telemetry:record/{t=NR} /^lock:release/{r=NR} END{print (t && r && t<r) ? "yes" : "no"}' "$GDP_CALLS")" \
    "3b-b: telemetry is recorded BEFORE the lock is released, so the record can carry the lock-hold age (#6136)"
assert_contains "$(cat "$GDP_CALLS")" '--pr 123 --duration-sec 42 --files WORK_LOG.md' \
    "3b-b: the record carries the PR number, the lock-hold age and the changed files"

# 3b-c. A debounced tick: the classification and the refused render's hash
# surface verbatim in the line — spaces, parens and `<` included.
tick c
"$LOOM_DAEMON_SELF_BIN" guide work-plan-receipt record --docs-worktree "$GDP_WT" \
    --outcome 'debounced (elapsed 300s < window 3600s)' --render-hash 6c47a827e98f
guide_docs_pr_run
assert_eq "$GDP_RC" "0" "3b-c: the tick exits 0"
assert_body_shape "3b-c"
assert_contains "$(guide_docs_pr_body)" '- **WORK_PLAN check**: debounced (elapsed 300s < window 3600s) (render-hash 6c47a827e98f, ' \
    "3b-c: a debounced receipt renders verbatim into the PR body"

# 3b-d. An empty `receipt=` value is no outcome: the file exists and the line
# still says NOT RUN (the shell's `[ -n "$wp_file_val" ]`).
tick d
printf 'receipt=\nrender_hash=6c47a827e98f\n' > "$GDP_WT/.loom-work-plan-receipt"
guide_docs_pr_run
assert_eq "$GDP_RC" "0" "3b-d: the tick exits 0"
assert_contains "$(guide_docs_pr_body)" '- **WORK_PLAN check**: NOT RUN (render-hash none, ' \
    "3b-d: an empty receipt value falls back to NOT RUN / none"

# ---------------------------------------------------------------------------
# Test 4: the no-free-text rule is stated in the role text
# ---------------------------------------------------------------------------
echo ""
echo "Test 4: the role text forbids plan-status claims outside the receipt line"

assert_grep "is the PR body's only plan-status" "$GUIDE_MD" \
    "Step 5's prose states the check line is the PR body's only plan-status claim"
assert_grep "states WORK_PLAN's status only through the" "$GUIDE_MD" \
    "the phase Constraints list carries the no-free-text rule (#14204)"
assert_grep 'free-text a claim like "WORK_PLAN.md is' "$GUIDE_MD" \
    "the rule names the forbidden free-text form explicitly"

# ---------------------------------------------------------------------------
# Test 5: THE RECEIPTS, executed — extracted lines evaluated verbatim
# ---------------------------------------------------------------------------
echo ""
echo "Test 5: extracted receipt lines, evaluated in a sandbox, classify each outcome"

# The receipt helpers, extracted verbatim from guide.md for the sandbox.
RECORD_FN="$(awk '/^record_work_plan_receipt\(\) \{/{flag=1} flag{print} /^\}/{flag=0}' "$GUIDE_MD")"
READ_FN="$(awk '/^read_work_plan_receipt_field\(\) \{/{flag=1} flag{print} /^\}/{flag=0}' "$GUIDE_MD")"
if [[ -n "$RECORD_FN" && -n "$READ_FN" ]]; then
    pass "extracted record_work_plan_receipt()/read_work_plan_receipt_field() from guide.md"
else
    fail "could not extract the receipt helper functions from guide.md"
fi

# 5c. The debounced receipt assignment, extracted from update_work_plan(),
# composes its elapsed/window figures from the live arithmetic variables.
DEBOUNCED_LINE="$(grep -m1 'record_work_plan_receipt "debounced' "$GUIDE_MD" | sed 's/^[[:space:]]*//')"
SANDBOX_RUN="$SANDBOX/debounced"
mkdir -p "$SANDBOX_RUN"
{
    printf 'DOCS_WT=%q\n' "$SANDBOX_RUN"
    printf '%s\n' "$RECORD_FN"
    printf 'elapsed=300\ndebounce_secs=3600\n'
    printf '%s\n' "$DEBOUNCED_LINE"
    printf '%s\n' 'printf "%s\n" "$WORK_PLAN_RECEIPT"'
} > "$SANDBOX_RUN/run.sh"
RESULT="$(bash "$SANDBOX_RUN/run.sh")"
assert_eq "$RESULT" "debounced (elapsed 300s < window 3600s)" \
    "the extracted debounced assignment composes elapsed/window from the tick's arithmetic"

# 5i. The writer, run as its OWN process, then the reader in a SECOND process.
SANDBOX_RUN="$SANDBOX/cross-process"
mkdir -p "$SANDBOX_RUN"
{
    printf 'DOCS_WT=%q\n' "$SANDBOX_RUN"
    printf '%s\n' "$RECORD_FN"
    printf 'WORK_PLAN_RENDER_HASH=cafe00112233\n'
    printf '%s\n' 'record_work_plan_receipt "write-failed"'
} > "$SANDBOX_RUN/step3.sh"
{
    printf 'DOCS_WT=%q\n' "$SANDBOX_RUN"
    printf '%s\n' "$RECORD_FN" "$READ_FN"
    printf '%s\n' 'printf "%s|%s|%s\n" "${WORK_PLAN_RECEIPT:-unset}" "$(read_work_plan_receipt_field receipt)" "$(read_work_plan_receipt_field render_hash)"'
} > "$SANDBOX_RUN/step5.sh"
bash "$SANDBOX_RUN/step3.sh"
RESULT="$(bash "$SANDBOX_RUN/step5.sh")"
assert_eq "$RESULT" "unset|write-failed|cafe00112233" \
    "write-failed recorded by one process is recovered by a second process"

# 5j. Entry reset: update_work_plan() clears any stale file BEFORE its first
# early return (the skipDocs one), so a stale file cannot leak. #15219: the
# reset is the verb call — an inline `rm` on the variable-built path would be
# denied by the default guard before it could run.
RESET_LINE='loom-daemon guide work-plan-receipt reset --docs-worktree "$DOCS_WT"'
FIRST_RM_LINE="$(grep -nF "$RESET_LINE" <<<"$UWP_BODY" | head -1 | cut -d: -f1)"
FIRST_RETURN_LINE="$(grep -n 'return 1' <<<"$UWP_BODY" | head -1 | cut -d: -f1)"
# The skipDocs guard must stay the function's first statement (test-guide-skip-docs.sh),
# so the reset lives INSIDE that branch (before its `return 1`) AND right after it.
RM_COUNT="$(grep -cF "$RESET_LINE" <<<"$UWP_BODY")"
if [[ "$RM_COUNT" -ge 2 && -n "$FIRST_RM_LINE" && -n "$FIRST_RETURN_LINE" && "$FIRST_RM_LINE" -lt "$FIRST_RETURN_LINE" ]]; then
    pass "update_work_plan() resets the stale receipt file (via the verb) before the skipDocs early return and again after it"
else
    fail "update_work_plan() must reset the stale receipt file before its first early return (reset at ${FIRST_RM_LINE:-none}, return at ${FIRST_RETURN_LINE:-none})"
fi
assert_not_contains "$UWP_BODY" 'rm -f ' \
    "update_work_plan() performs no inline rm — the receipt reset rides the verb (#15219)"

# ---------------------------------------------------------------------------
# Test 6: the render-hash line computes the real sha256 prefix
# ---------------------------------------------------------------------------
echo ""
echo "Test 6: WORK_PLAN_RENDER_HASH is the first 12 hex of the body's sha256"

HASH_LINE="$(grep -m1 'WORK_PLAN_RENDER_HASH="$(printf' "$GUIDE_MD" | sed 's/^[[:space:]]*//')"
SANDBOX_RUN="$SANDBOX/hash"
mkdir -p "$SANDBOX_RUN"
FIXTURE_RENDER='## Ready

- **#1234**: fixture issue
'
{
    printf 'new_body=%q\n' "$FIXTURE_RENDER"
    printf '%s\n' "$HASH_LINE"
    printf '%s\n' 'printf "%s\n" "$WORK_PLAN_RENDER_HASH"'
} > "$SANDBOX_RUN/run.sh"
RESULT="$(bash "$SANDBOX_RUN/run.sh")"
EXPECTED_HASH="$(printf '%s\n' "$FIXTURE_RENDER" | { sha256sum 2>/dev/null || shasum -a 256; } | cut -c1-12)"
assert_eq "$RESULT" "$EXPECTED_HASH" \
    "the extracted hash assignment equals an independently computed 12-hex sha256 prefix"

# ---------------------------------------------------------------------------
# Test 7: the generated SKILL.md mirror is in sync (#14204)
# ---------------------------------------------------------------------------
echo ""
echo "Test 7: the loom-guide SKILL.md mirror carries the receipt contract"

# Same installed-first resolution as guide.md above: the skill mirror ships
# under defaults/, and a consumer repo's installed copy (if it has one) sits
# at .agents/skills/. Neither layout present -> nothing to assert here.
if [[ -f "$REPO_ROOT/.agents/skills/loom-guide-documents/SKILL.md" ]]; then
    SKILL_MD="$REPO_ROOT/.agents/skills/loom-guide-documents/SKILL.md"
elif [[ -f "$REPO_ROOT/defaults/.agents/skills/loom-guide-documents/SKILL.md" ]]; then
    SKILL_MD="$REPO_ROOT/defaults/.agents/skills/loom-guide-documents/SKILL.md"
else
    echo "SKIP: no loom-guide SKILL.md mirror in this layout" >&2
    SKILL_MD=""
fi
if [[ -n "$SKILL_MD" ]]; then
    assert_grep 'WORK_PLAN_RECEIPT' "$SKILL_MD" \
        "the generated SKILL.md mirror was regenerated with the receipt variable"
    assert_grep 'WORK_PLAN check' "$SKILL_MD" \
        "the generated SKILL.md mirror was regenerated with the check line"
    assert_doc_contains "$SKILL_MD" 'loom-daemon guide create-docs-pr --docs-worktree "$DOCS_WT"' \
        "the generated SKILL.md mirror carries the Step 5 verb call (#15851)"
    assert_doc_lacks "$SKILL_MD" 'create_docs_pr() {' \
        "the generated SKILL.md mirror no longer carries the inline function"
fi

# ---------------------------------------------------------------------------
echo ""
echo "================================"
echo "Tests run:    $TESTS_RUN"
echo -e "Tests passed: ${GREEN}${TESTS_PASSED}${NC}"
if [[ $TESTS_FAILED -gt 0 ]]; then
    echo -e "Tests failed: ${RED}${TESTS_FAILED}${NC}"
    exit 1
fi
echo "All tests passed"
exit 0
