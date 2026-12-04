#!/usr/bin/env bash
# test-guide-docs-pr-race.sh - Regression suite: does the existing
# single-writer discipline for Guide's Document Maintenance phase (Step 1's
# open-docs-PR check + Step 5's uncached OPEN_DOCS_PR_RECHECK, #5573/#5615)
# actually bound a multi-host race on the SAME debounce-eligible delta to
# exactly one `gh pr create` (Issue #6327), does it survive GitHub
# search-index propagation lag (Issue #7354 -- see Scenario 5 below), does
# it see a docs PR sitting beyond the first page of open PRs
# (Issue #15841 -- see Scenarios 6-8 below), AND is Step 5's recheck
# self-sufficient when its shell never saw Step 1's helper definition
# (Issue #15863 -- see Scenario 9 below).
#
# ## Why this suite exists
#
# Issue #6327 was filed observing N-host duplicate `docs: Guide document
# maintenance update` PRs and initially asked for a generic lease/claim
# primitive for this phase -- "the way sweeps now have it" (#6165). Live
# forge-history verification (see the issue's "Verified corrections" +
# "Curator Enhancement" sections) found that premise incomplete: the
# lock+recheck combination this suite exercises was ALREADY implemented
# (`docs-guide-lock.sh`, #5573, same-host mkdir lock; the Step 5 uncached
# recheck, #5615, cross-host TOCTOU narrowing) before this issue was ever
# filed. What was missing was a REGRESSION TEST that actually simulates the
# interleaving and proves the combination holds, rather than asserting it by
# code-inspection/comments alone -- exactly the gap
# `test-sweep-lease-fence-race.sh` (#6315) closed for the analogous
# sweep-side lease fencing check. This suite mirrors that test's shape:
# extract the REAL command lines from the prompt, run them against a shared
# stubbed forge state across a sequence of simulated host attempts, and
# assert the aggregate `gh pr create` count.
#
# ## Why this is a separate suite from test-docs-guide-lock.sh
#
# `test-docs-guide-lock.sh` already unit-tests `docs-guide-lock.sh` itself
# (acquire/release/staleness reaping) in isolation. That is necessary but not
# sufficient: `docs-guide-lock.sh` is explicitly SAME-HOST ONLY (see its own
# header comment and guide.md's Step 1 "#5615 GAP" note) -- it can never, by
# itself, prove anything about a CROSS-HOST race, which is exactly the shape
# #6327 was filed against. This suite does not re-test the lock; it tests
# the Step 1 check + Step 5 recheck PAIR that guide.md documents as the
# cross-host mitigation, using a harness that models two-or-more INDEPENDENT
# hosts (no shared lock file) contending for the same forge state.
#
# ## Harness shape
#
# A fake shared "forge" is a JSON array of open docs-maintenance PRs in a
# temp file. `simulate_tick <host>` runs the REAL Step 1 block and, if it
# lets the tick proceed, the REAL Step 5 recheck block (both extracted
# verbatim from guide.md) against that shared store -- each block calls the
# one paginating read `find_open_docs_pr()`, Step 1 via `$GH_READ`, Step 5
# via bare `gh` per the #5615 "deliberately uncached" requirement. Only if
# BOTH checks come back empty does the simulated tick "create" a PR --
# appending an entry to the shared store and to `created.log`. Ticks are
# invoked in an explicit, documented order that models a specific timeline
# of forge-visible events (identical technique to
# `test-sweep-lease-fence-race.sh`'s `simulate_sweep_attempt` sequencing --
# this is not real OS-level concurrency, it is a deterministic reconstruction
# of the sequence of forge reads/writes that a genuine race produces).
#
# ## Scope (read before assuming this "proves no race is possible")
#
# This suite proves the REALISTIC race shape guide.md's own Step 1 comment
# describes as what the recheck narrows the window DOWN TO: two-or-more hosts
# that both pass Step 1 near-simultaneously (both see "no open PR"), but
# whose Step 5 rechecks are NOT the same forge read -- i.e. the winner's
# `gh pr create` has already landed on the forge by the time a loser's
# recheck runs. Every Guide tick does substantial work (rendering doc bodies,
# git operations) between Step 1 and Step 5, so in practice two hosts'
# Step-5 moments are separated by real wall-clock time even when their
# Step-1 checks were nearly simultaneous -- this is the scenario the #5615
# fix actually targets, and the one the issue's own "Verified corrections"
# analysis found no counter-evidence against in live forge history.
# It deliberately does NOT claim to prove atomicity for the case where two
# hosts' Step 5 rechecks both read the SAME pre-create forge state (an
# exact simultaneous double-recheck) -- guide.md's own Step 1 comment
# already documents that residual gap ("narrowing... not a hard guarantee").
# Closing that residual sliver, if it is ever observed live, is exactly the
# "the new regression test finds the existing lock+recheck insufficient"
# trigger condition #6327 names for building a real lease primitive --
# which this suite does not attempt, per the issue's explicit instruction
# not to build one preemptively.
#
# ## Scenario 5 (#7354): search-index propagation lag
#
# #7352/#7353 recurred the exact race Scenarios 2-4 prove is closed --
# despite the lock+recheck combination being present and correct by every
# check above. Root cause: the pre-#7354 Step 1/Step 5 lines queried GitHub's
# search/issues index (`--search "head:docs/guide-update"`), a SEPARATE,
# eventually-consistent store from the primary Pulls List API `gh pr create`
# writes to. "Uncached" (bare `gh`, no `gh-cached` TTL) only guarantees a
# fresh read of the local HTTP cache -- it says nothing about how fresh
# GitHub's own search index is relative to the Pulls List API, and that index
# can lag by minutes. Scenario 5 models this with a second, independently-
# synced "search index" store and shows: (a) the OLD `--search`-based line
# reproduces the #7352/#7353 duplicate-create when the search index hasn't
# caught up, (b) the FIX -- a plain `pr list --state open` read filtered
# client-side on `headRefName`, which never touches the search index -- does
# not, and (c) the OLD line was not wrong in general, only late (it does find
# the PR once the search index is synced), confirming this is a timing bug in
# the query shape rather than a logic bug in the recheck itself.
#
# ## Scenarios 6-8 (#15841): a docs PR beyond page one
#
# Both guards then read that listing as `gh pr list --state open --limit
# 100` -- PAGE ONE ONLY. A busy repo carries hundreds of open PRs, so a docs
# branch at rank 101+ was invisible to Step 1 AND to Step 5's recheck, both
# answered "no docs PR open", and a second host's tick opened a duplicate.
# The fix is ONE helper, `find_open_docs_pr()`: it pages the primary
# open-pulls listing (REST `repos/{owner}/{repo}/pulls?state=open`, 100 rows
# per page) until a `docs/guide-update` head or a last page shorter than the
# page size, and exits 1 when ANY page fails to read -- an unread page is
# "unknown", never "absent". Both steps call it, so the recheck is literally
# the check Step 1 ran, and each step defers (releasing the lock; Step 5
# without pushing) on a non-zero exit.
#
# The stub forge now serves REAL page boundaries -- it used to ignore the
# requested `--limit` and hand jq the whole store, which is exactly why this
# bug could not show up in Scenarios 1-5 -- records every page it serves,
# and can fail a chosen page (LOOM_TEST_FAIL_PAGE). Scenarios 6-8 also
# execute the guard BLOCKS around each read against a stub
# docs-guide-lock.sh and a stub git, so "released the lock" and "never
# pushed" are counted rather than assumed.
#
# ## Scenario 9 (#15863): Step 5 in a shell that never saw Step 1's helper
#
# guide.md runs Steps 1-5 as separate Bash invocations, so a function
# defined in Step 1's fence is not something Step 5's shell can count on.
# Until #15863 the ONLY definition lived in Step 1's fence, and this suite
# could not see the gap: it eval'd that one extracted definition into its
# own shell and ran both guard blocks there, so the helper was always
# defined for both. guide.md now re-states the definition, byte-identically,
# at the top of Step 5's fence, and Step 5's recheck checks `declare -F`
# BEFORE calling the helper. This suite extracts BOTH definitions and
# asserts they still agree byte for byte, then runs the Step 5 block in a
# subshell with the helper unset: once with no definition at all (the
# deferral must name the missing helper, not "a page failed", and must not
# touch the forge), once with ONLY Step 5's own copy (the recheck must
# proceed as normal).
#
# Usage:
#   ./.loom/scripts/tests/test-guide-docs-pr-race.sh

set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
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

# Local assert_eq kept for its compact one-line failure message. Argument
# order is (expected, actual, msg), the same as the shared helper -- every
# call in this suite passes the expected value first.
assert_eq() {
    local expected="$1" actual="$2" msg="$3"
    if [[ "$actual" == "$expected" ]]; then pass "$msg"; else fail "$msg (got '$actual', expected '$expected')"; fi
}

if [[ ! -f "$GUIDE_MD" ]]; then
    echo -e "${RED}FATAL${NC}: guide.md not found at $GUIDE_MD"
    exit 1
fi

if ! command -v jq >/dev/null 2>&1; then
    echo -e "${RED}FATAL${NC}: jq is required for this suite"
    exit 2
fi

# ---------------------------------------------------------------------------
# Test 1: guide.md defines the one paginating open-docs-PR read and wires
# BOTH guard sites to it -- sanity check before we extract and execute them.
# ---------------------------------------------------------------------------
echo "Test 1: guide.md defines find_open_docs_pr() in both guard fences and wires the Step 1 check and Step 5 uncached recheck to it"

# The one open-docs-PR read both Guide steps share (#15841), defined TWICE
# on purpose (#15863): once per fence, because Steps 1-5 run as separate
# Bash invocations and Step 5's shell cannot count on Step 1's definition.
# Exactly two -- a missing copy leaves a step leaning on another shell
# again, and a third is an unpinned copy nobody checks. Byte-identity of
# the two is asserted on the extracted text below.
FIND_DEF_COUNT="$(grep -c '^find_open_docs_pr() {' "$GUIDE_MD")"
assert_eq "2" "$FIND_DEF_COUNT" \
    "find_open_docs_pr() is defined exactly twice -- Step 1's fence and Step 5's (#15841, #15863)"
assert_grep '^if ! OPEN_DOCS_PR="\$\(find_open_docs_pr "\$GH_READ"\)"; then' "$GUIDE_MD" \
    "Step 1 reads through find_open_docs_pr with \$GH_READ (may be cached) and checks its exit status"
assert_grep '^  if ! OPEN_DOCS_PR_RECHECK="\$\(find_open_docs_pr gh\)"; then' "$GUIDE_MD" \
    "Step 5's recheck reads through find_open_docs_pr with bare gh (deliberately uncached, #5615) and checks its exit status"
assert_grep '^  if ! declare -F find_open_docs_pr >/dev/null; then' "$GUIDE_MD" \
    "Step 5 checks the helper is defined (declare -F) before calling it, so a missing definition is named instead of reported as a failed page (#15863)"
assert_grep '#6327 CORRECTED UNDERSTANDING' "$GUIDE_MD" \
    "guide.md documents the #6327 corrected understanding near the Step 1 lock/recheck block"
# #7354: neither guard line may use `--search` any more -- that routes through
# GitHub's eventually-consistent search index, which is what actually caused
# #7352/#7353 (see Scenario 5 below), not a cache/staleness bug in gh itself.
if grep -qF 'pr list --state open --search "head:docs/guide-update"' "$GUIDE_MD"; then
    fail "(1) neither Step 1 nor Step 5 guard line uses --search (#7354 -- search index lag, not staleness)"
else
    pass "(1) neither Step 1 nor Step 5 guard line uses --search (#7354 -- search index lag, not staleness)"
fi
# #15841: neither guard may be a fixed `--limit` read again. A `--limit` can
# only ever prove absence for the first N rows, and both guards proved
# exactly that -- and nothing else -- with `--limit 100`.
if grep -qE '^(  )?OPEN_DOCS_PR(_RECHECK)?=.*--limit [0-9]+' "$GUIDE_MD"; then
    fail "(1) an open-docs-PR guard still reads with a fixed --limit (#15841 -- page one only)"
else
    pass "(1) neither open-docs-PR guard reads with a fixed --limit any more (#15841)"
fi

# ---------------------------------------------------------------------------
# Extract the read and the two guard blocks VERBATIM so this suite can never
# silently drift from the actual prompt text (mirrors
# test-guide-work-log-debounce.sh's JQ_EXPR extraction style):
#   - find_open_docs_pr(): by function name, Nth definition -- 1 is Step
#     1's fence, 2 is Step 5's (#15863). Both are extracted so their
#     byte-identity is asserted, not assumed.
#   - Step 1: from the read's `if !` through the open-PR skip block that
#     follows it (two top-level if/fi pairs: the failed-read deferral, then
#     the #13897 mergeability-aware skip).
#   - Step 5: from the `declare -F` guard through the push line it guards,
#     so the missing-helper deferral (#15863) runs in order ahead of the
#     recheck it protects.
# ---------------------------------------------------------------------------
extract_nth_find_def() {
    awk -v n="$1" '
        /^find_open_docs_pr\(\) \{/ { c++; if (c == n) flag = 1 }
        flag { print }
        flag && /^\}/ { exit }
    ' "$GUIDE_MD"
}
FIND_SRC_STEP1="$(extract_nth_find_def 1)"
FIND_SRC_STEP5="$(extract_nth_find_def 2)"
STEP1_BLOCK="$(awk '/^if ! OPEN_DOCS_PR=/{flag=1} flag{print} flag && /^fi$/{c++; if (c==2) exit}' "$GUIDE_MD")"
STEP5_BLOCK="$(awk '/^  if ! declare -F find_open_docs_pr /{flag=1} flag{print} flag && /^  git -C "\$DOCS_WT" push -u origin "\$branch"$/{exit}' "$GUIDE_MD")"

if [[ -z "$FIND_SRC_STEP1" || -z "$FIND_SRC_STEP5" || -z "$STEP1_BLOCK" || -z "$STEP5_BLOCK" ]]; then
    echo -e "${RED}FATAL${NC}: could not extract find_open_docs_pr() (Step 1's and Step 5's copies) or the Step 1 / Step 5 guard blocks from guide.md"
    exit 2
fi
if ! bash -n <<<"$FIND_SRC_STEP1" || ! bash -n <<<"$FIND_SRC_STEP5"; then
    echo -e "${RED}FATAL${NC}: an extracted find_open_docs_pr() does not parse"
    exit 2
fi
# #15863: "the same helper" is only a claim while the bytes agree. A
# one-character edit to one fence that never reaches the other would make
# Step 5's recheck a different check from the one Step 1 ran -- silently.
assert_eq "$FIND_SRC_STEP1" "$FIND_SRC_STEP5" \
    "(1) Step 5's find_open_docs_pr() is byte-identical to Step 1's (#15863 -- one helper, two fences, pinned)"
# Pin the call shape of each extracted block: Step 1 may read through
# $GH_READ, Step 5 must not (it needs a fresh, uncached read).
assert_contains "$STEP1_BLOCK" 'find_open_docs_pr "$GH_READ"' "(1) the extracted Step 1 block reads through \$GH_READ"
assert_contains "$STEP5_BLOCK" 'find_open_docs_pr gh)' "(1) the extracted Step 5 block reads through bare gh"
assert_not_contains "$STEP5_BLOCK" '$GH_READ' "(1) the extracted Step 5 block never touches \$GH_READ/gh-cached"
assert_contains "$STEP5_BLOCK" 'push -u origin' "(1) the extracted Step 5 block runs through the push it guards"
# #15863: the guard has to run BEFORE the call, not after it -- otherwise an
# undefined helper still reaches the forge read (exit 127) and its "a page
# failed" deferral first. Compare the two line numbers inside the block.
GUARD_LINE="$(grep -n '^  if ! declare -F find_open_docs_pr ' <<<"$STEP5_BLOCK" | cut -d: -f1)"
CALL_LINE="$(grep -n 'find_open_docs_pr gh)' <<<"$STEP5_BLOCK" | cut -d: -f1)"
if [[ -n "$GUARD_LINE" && -n "$CALL_LINE" && "$GUARD_LINE" -lt "$CALL_LINE" ]]; then
    pass "(1) the extracted Step 5 block checks declare -F find_open_docs_pr (line $GUARD_LINE) before calling it (line $CALL_LINE) (#15863)"
else
    fail "(1) the extracted Step 5 block must check declare -F find_open_docs_pr before calling it (#15863)"
fi

eval "$FIND_SRC_STEP1"

# The PRE-#15841 guard lines, hardcoded (guide.md no longer contains them) so
# Scenario 6 can demonstrate the page-one-only miss they caused -- the same
# device Scenario 5 uses for the pre-#7354 line below.
OLD_STEP1_LINE='OPEN_DOCS_PR=$("$GH_READ" pr list --state open --limit 100 --json number,headRefName --jq '\''[.[] | select(.headRefName | startswith("docs/guide-update"))][0].number // empty'\'')'
OLD_STEP5_LIMIT_LINE='OPEN_DOCS_PR_RECHECK=$(gh pr list --state open --limit 100 --json number,headRefName --jq '\''[.[] | select(.headRefName | startswith("docs/guide-update"))][0].number // empty'\'')'
# The PRE-#7354 Step 5 line (search-index read), kept for Scenario 5.
OLD_STEP5_LINE='OPEN_DOCS_PR_RECHECK=$(gh pr list --state open --search "head:docs/guide-update" --json number --jq '\''.[0].number // empty'\'')'

# ---------------------------------------------------------------------------
# Harness: a shared fake-forge store of open PRs; a stub `gh` that serves
# REAL page boundaries and records every page; a stub `git` that counts
# pushes; and a stub docs-guide-lock.sh that counts releases.
# ---------------------------------------------------------------------------
STUB_DIR="$(mktemp -d)"
trap 'rm -rf "$STUB_DIR" 2>/dev/null || true' EXIT

STORE="$STUB_DIR/open-prs.json"
CREATED_LOG="$STUB_DIR/created.log"
EVENT_LOG="$STUB_DIR/events.log"
PAGE_LOG="$STUB_DIR/pages.log"
PUSH_LOG="$STUB_DIR/pushes.log"
LOCK_LOG="$STUB_DIR/lock.log"
RUN_DIR="$STUB_DIR/run"
mkdir -p "$RUN_DIR/.loom/scripts"

cat > "$STUB_DIR/gh" <<'STUB'
#!/usr/bin/env bash
# Stub forge answering the query shapes this suite exercises, against a
# fake-forge JSON array of open PRs ({"number": N, "headRefName": "..."}):
#   1. `api repos/{owner}/{repo}/pulls?state=open&per_page=100&page=N`
#      (find_open_docs_pr's per-page read, #15841) -- serves page N of
#      $LOOM_TEST_STORE, 100 rows each, in the REST shape (`.head.ref`). This
#      is the primary Pulls List API: always fresh. A page equal to
#      $LOOM_TEST_FAIL_PAGE fails (exit 1) the way a 5xx would. Every page
#      request is appended to $LOOM_TEST_PAGE_LOG -- how the suite proves
#      early stop (no page past a match) and full traversal (every page read
#      before absence is declared).
#   2. `pr list --state open --limit N --json number,headRefName --jq FILTER`
#      (the PRE-#15841 page-one-only lines, Scenario 6's bug reproduction)
#      -- the first N rows of $LOOM_TEST_STORE, FILTER applied.
#   3. `pr list --state open --search "..." --json number --jq FILTER` (the
#      PRE-#7354 line, Scenario 5 only) -- reads $LOOM_TEST_SEARCH_STORE if
#      set, else $LOOM_TEST_STORE. Scenario 5 updates this copy on its own
#      schedule to model GitHub's search/issues index lagging behind the
#      primary Pulls List API.
#   4. `pr view N --json mergeable,mergeStateStatus --jq FILTER` (Step 1's
#      #13897 mergeability read) -- $LOOM_TEST_PR_VIEW_JSON, default
#      mergeable/BLOCKED (the plain awaiting-review skip).
STORE="${LOOM_TEST_STORE:?stub gh: LOOM_TEST_STORE not set}"
SEARCH_STORE="${LOOM_TEST_SEARCH_STORE:-$STORE}"
PAGE_LOG="${LOOM_TEST_PAGE_LOG:?stub gh: LOOM_TEST_PAGE_LOG not set}"

if [[ "$1" == "api" ]]; then
  url="$2"
  if [[ "$url" != 'repos/{owner}/{repo}/pulls?state=open&per_page=100&page='* ]]; then
    echo "stub gh: unhandled api url: $url" >&2
    exit 3
  fi
  page="${url##*=}"
  echo "api:$page" >> "$PAGE_LOG"
  if [[ -n "${LOOM_TEST_FAIL_PAGE:-}" && "$LOOM_TEST_FAIL_PAGE" == "$page" ]]; then
    echo "stub gh: page $page: HTTP 502 (simulated failed page)" >&2
    exit 1
  fi
  s=$(( (page - 1) * 100 )); e=$(( page * 100 ))
  jq -c --argjson s "$s" --argjson e "$e" \
    '[.[$s:$e][] | {number, head: {ref: .headRefName}}]' "$STORE"
  exit 0
fi

if [[ "$1" == "pr" && "$2" == "view" ]]; then
  shift 2
  filter=""
  while [[ $# -gt 0 ]]; do
    case "$1" in
      --jq) filter="$2"; shift 2 ;;
      *) shift ;;
    esac
  done
  jq -r "$filter" <<<"${LOOM_TEST_PR_VIEW_JSON:-{\"mergeable\": true, \"mergeStateStatus\": \"BLOCKED\"}}"
  exit 0
fi

if [[ "$1" == "pr" && "$2" == "list" ]]; then
  shift 2
  filter=""; limit=""; is_search=0
  while [[ $# -gt 0 ]]; do
    case "$1" in
      --search) is_search=1; shift 2 ;;
      --jq) filter="$2"; shift 2 ;;
      --limit) limit="$2"; shift 2 ;;
      *) shift ;;
    esac
  done
  if [[ "$is_search" == "1" ]]; then
    jq -c "$filter" "$SEARCH_STORE"
  elif [[ -n "$limit" ]]; then
    jq -c --argjson n "$limit" '.[0:$n]' "$STORE" | jq -c "$filter"
  else
    jq -c "$filter" "$STORE"
  fi
  exit 0
fi
echo "stub gh: unhandled args: $*" >&2
exit 3
STUB
chmod +x "$STUB_DIR/gh"

cat > "$STUB_DIR/git" <<'STUB'
#!/usr/bin/env bash
# Only `git -C <worktree> push ...` reaches this stub (the push the Step 5
# recheck guards): record it. Anything else is unhandled.
if [[ "$3" == "push" ]]; then
  echo "push" >> "${LOOM_TEST_PUSH_LOG:?stub git: LOOM_TEST_PUSH_LOG not set}"
  exit 0
fi
echo "stub git: unhandled args: $*" >&2
exit 3
STUB
chmod +x "$STUB_DIR/git"

# The guard blocks call ./.loom/scripts/docs-guide-lock.sh relative to cwd,
# so the run directory carries a stub that records releases.
cat > "$RUN_DIR/.loom/scripts/docs-guide-lock.sh" <<'STUB'
#!/usr/bin/env bash
echo "release" >> "${LOOM_TEST_LOCK_LOG:?stub lock: LOOM_TEST_LOCK_LOG not set}"
STUB
chmod +x "$RUN_DIR/.loom/scripts/docs-guide-lock.sh"

export LOOM_TEST_STORE="$STORE"
export LOOM_TEST_PAGE_LOG="$PAGE_LOG"
export LOOM_TEST_PUSH_LOG="$PUSH_LOG"
export LOOM_TEST_LOCK_LOG="$LOCK_LOG"
export PATH="$STUB_DIR:$PATH"
export GH_READ="gh"   # matches guide.md's fallback when gh-cached is absent

reset_state() {
    echo '[]' > "$STORE"
    : > "$CREATED_LOG"
    : > "$EVENT_LOG"
    : > "$PAGE_LOG"
    : > "$PUSH_LOG"
    : > "$LOCK_LOG"
    unset LOOM_TEST_SEARCH_STORE LOOM_TEST_FAIL_PAGE
}

# BSD paste (macOS) takes stdin only through an explicit `-` operand, never
# through a bare redirect.
page_requests() { paste -sd' ' - < "$PAGE_LOG"; }
push_count() { wc -l < "$PUSH_LOG" | tr -d '[:space:]'; }
lock_release_count() { wc -l < "$LOCK_LOG" | tr -d '[:space:]'; }

next_pr_number() {
    # 1000 + however many PRs (open or historically created) already exist,
    # so numbers never collide across a scenario's whole timeline.
    local n
    n=$(( 1000 + $(wc -l < "$CREATED_LOG" | tr -d '[:space:]') ))
    echo "$n"
}

# create_pr_entry <n> -- appends {"number": n, "headRefName":
# "docs/guide-update-<n>"} to $STORE. Centralized so every scenario's "a PR
# just got created" step produces an entry shaped the way the #7354 fix
# (needs .headRefName), the PRE-#7354 line (needs only .number, since its
# store was implicitly pre-filtered to docs PRs) and the #15841 paged read
# (the stub re-shapes it to `.head.ref`) can all read.
create_pr_entry() {
    local n="$1"
    jq --argjson n "$n" --arg h "docs/guide-update-$n" \
        '. + [{"number": $n, "headRefName": $h}]' "$STORE" > "$STORE.tmp" && mv "$STORE.tmp" "$STORE"
}

# add_docs_pr <n> -- an open docs PR lands on the forge (another host's
# tick, or this one). Alias of create_pr_entry, named for the "it appeared
# between the steps" moments in Scenarios 6-8.
add_docs_pr() { create_pr_entry "$1"; }

# seed_unrelated <count> [<first-number>] -- make the store hold <count>
# open PRs with ordinary (non-docs) heads, numbered from <first-number>.
seed_unrelated() {
    jq -n --argjson s "${2:-1}" --argjson c "$1" \
        '[range($s; $s + $c) | {number: ., headRefName: "feature/issue-\(.)"}]' > "$STORE"
}

# append_unrelated <count> <first-number> -- add <count> more unrelated open
# PRs after whatever the store already holds.
append_unrelated() {
    jq --argjson s "$2" --argjson c "$1" \
        '. + [range($s; $s + $c) | {number: ., headRefName: "feature/issue-\(.)"}]' "$STORE" > "$STORE.tmp" && mv "$STORE.tmp" "$STORE"
}

# run_step1 -- executes the real Step 1 guard blocks (the failed-read
# deferral AND the #13897 open-PR skip) inside a subshell of this function so
# their `return` works, from the run directory so the stub lock is what they
# release. Prints STEP1_PASSED only when the tick proceeds past both guards.
run_step1() {
    # Both "unused" locals are consumed by the eval'd Step 1 block below.
    # shellcheck disable=SC2034
    local OPEN_DOCS_PR="" OPEN_DOCS_PR_STATE=""
    (
        cd "$RUN_DIR" || exit 1
        eval "$STEP1_BLOCK"
        echo "STEP1_PASSED"
    ) 2>&1
}

# run_step5 -- executes the real Step 5 recheck block through the push line
# it guards. Prints STEP5_PUSHED only when the recheck let the tick reach
# (and run) the push; a found PR or a failed page `return`s before it.
run_step5() {
    # All three "unused" locals are consumed by the eval'd Step 5 block below.
    # shellcheck disable=SC2034
    local OPEN_DOCS_PR_RECHECK="" DOCS_WT="$RUN_DIR/docs-wt" branch="docs/guide-update-stub"
    (
        cd "$RUN_DIR" || exit 1
        eval "$STEP5_BLOCK"
        echo "STEP5_PUSHED"
    ) 2>&1
}

# run_step5_fresh [<find-src>] -- the #15863 shape: the real Step 5 block
# in a subshell that does NOT inherit this suite's find_open_docs_pr()
# (unset first), standing in for the separate Bash invocation Step 5
# really runs in. <find-src>, when given, is eval'd into that subshell
# beforehand -- pass $FIND_SRC_STEP5 to model Step 5's fence having brought
# its own copy; pass nothing to model the definition never having reached
# this shell at all. Prints STEP5_PUSHED only when the block reached (and
# ran) the push.
run_step5_fresh() {
    local helper_src="${1:-}"
    # All three "unused" locals are consumed by the eval'd Step 5 block below.
    # shellcheck disable=SC2034
    local OPEN_DOCS_PR_RECHECK="" DOCS_WT="$RUN_DIR/docs-wt" branch="docs/guide-update-stub"
    (
        cd "$RUN_DIR" || exit 1
        unset -f find_open_docs_pr
        if [[ -n "$helper_src" ]]; then
            eval "$helper_src"
        fi
        eval "$STEP5_BLOCK"
        echo "STEP5_PUSHED"
    ) 2>&1
}

# simulate_tick <host>
#
# Runs the REAL Step 1 block, then (only if it let the tick proceed) the REAL
# Step 5 block, both eval'd verbatim against the shared stub. On a genuine
# pass of BOTH guards, "creates" a PR: appends it to the shared store (making
# it visible to every subsequent simulate_tick call) and to created.log (the
# side effect this suite counts). Logs which guard (if any) caused a skip.
simulate_tick() {
    local host="$1" out
    out="$(run_step1)"
    if [[ "$out" != *STEP1_PASSED* ]]; then
        echo "$host: Step 1 stopped the tick (open docs PR found, or listing unreadable) -- skip" >> "$EVENT_LOG"
        return
    fi

    out="$(run_step5)"
    if [[ "$out" != *STEP5_PUSHED* ]]; then
        echo "$host: Step 5 recheck stopped the tick -- discard local commit, skip" >> "$EVENT_LOG"
        return
    fi

    local n
    n="$(next_pr_number)"
    create_pr_entry "$n"
    echo "$host" >> "$CREATED_LOG"
    echo "$host: Step 1 and Step 5 both empty -- created PR #$n" >> "$EVENT_LOG"
}

created_count() { wc -l < "$CREATED_LOG" | tr -d '[:space:]'; }
created_contents() { cat "$CREATED_LOG"; }

# ============================================================================
# Scenario 1: sequential (non-racing) ticks -- host B's tick starts only
# after host A's whole tick (including its Step 1 check through PR creation)
# has already landed on the forge. This is the common case (staggered role-
# runner cadence) and the cheapest one for Step 1 alone to handle -- Step 5
# never even needs to fire for host B.
# ============================================================================
echo ""
echo "--- Scenario 1: sequential ticks -- Step 1 alone is enough ---"
reset_state
simulate_tick host-A
simulate_tick host-B
assert_eq "1" "$(created_count)" "(1) exactly one PR created across two sequential (non-racing) ticks"
assert_eq "host-A" "$(created_contents)" "(1) the first host's tick is the one that created the PR"
assert_eq "1" "$(push_count)" "(1) the winning tick pushed exactly once"
assert_grep "host-B: Step 1" "$EVENT_LOG" \
    "(1) the second host's Step 1 check alone caught the already-open PR (Step 5 never needed to fire)"
assert_eq "1" "$(lock_release_count)" "(1) host B's skip released the lock exactly once"

# ============================================================================
# Scenario 2: genuine two-host race -- both hosts pass Step 1 while the
# store is still empty (interleaved starts), but host A reaches Step 5 (and
# creates) BEFORE host B's own Step 5 recheck runs -- the realistic shape
# the #5615 fix targets (near-simultaneous starts, staggered finishes, see
# "Scope" above). Modeled by NOT resetting the store between host A's full
# tick and host B's Step-1-already-passed continuation.
# ============================================================================
echo ""
echo "--- Scenario 2: interleaved starts, staggered finishes -- host A wins ---"
reset_state

# Both hosts' Step 1 checks run back-to-back while the store is still empty
# (this models the near-simultaneous start -- store genuinely has nothing
# open yet for EITHER read).
STEP1_A="$(find_open_docs_pr "$GH_READ")"
STEP1_B="$(find_open_docs_pr "$GH_READ")"
assert_eq "" "$STEP1_A" "(2) host A's Step 1 check finds nothing (store still empty at start)"
assert_eq "" "$STEP1_B" "(2) host B's Step 1 check ALSO finds nothing (genuine interleaved start, not sequential)"

# Host A now completes the rest of its tick first: Step 5 recheck (still
# empty) + create.
STEP5_A="$(find_open_docs_pr gh)"
assert_eq "" "$STEP5_A" "(2) host A's Step 5 recheck also finds nothing -- proceeds to create"
n="$(next_pr_number)"; create_pr_entry "$n"
echo "host-A" >> "$CREATED_LOG"
echo "host-A: Step 1 and Step 5 both empty -- created PR #$n" >> "$EVENT_LOG"

# Host B's Step 5 recheck runs AFTER host A's create has landed on the
# (shared) store -- this is the #5615 mitigation actually firing.
STEP5_B="$(find_open_docs_pr gh)"
assert_eq "$n" "$STEP5_B" \
    "(2) host B's Step 5 recheck now sees host A's just-created PR (the uncached #5615 recheck catching the race)"

assert_eq "1" "$(created_count)" "(2) exactly one PR created across the whole race (not zero, not two)"
assert_eq "host-A" "$(created_contents)" "(2) the surviving create belongs to the winner (host A) only"

# ============================================================================
# Scenario 3: same race, reversed winner -- proves the outcome depends on
# forge-visible ordering, not any host-identity bias baked into the checks.
# ============================================================================
echo ""
echo "--- Scenario 3: interleaved starts, staggered finishes -- host B wins ---"
reset_state

STEP1_A="$(find_open_docs_pr "$GH_READ")"
STEP1_B="$(find_open_docs_pr "$GH_READ")"
assert_eq "" "$STEP1_A" "(3) host A's Step 1 check finds nothing"
assert_eq "" "$STEP1_B" "(3) host B's Step 1 check also finds nothing"

# This time host B finishes first.
STEP5_B="$(find_open_docs_pr gh)"
n="$(next_pr_number)"; create_pr_entry "$n"
echo "host-B" >> "$CREATED_LOG"
echo "host-B: Step 1 and Step 5 both empty -- created PR #$n" >> "$EVENT_LOG"

STEP5_A="$(find_open_docs_pr gh)"
assert_eq "$n" "$STEP5_A" "(3) host A's Step 5 recheck now sees host B's just-created PR"

assert_eq "1" "$(created_count)" "(3) exactly one PR created (not zero, not two) -- winner determined by finish order, not identity"
assert_eq "host-B" "$(created_contents)" "(3) the surviving create belongs to the winner (host B) only"

# ============================================================================
# Scenario 4: three-host interleave on the same debounce-eligible delta --
# the acceptance criteria's "≥2 dispatchers" case, exercised at N=3. All
# three pass Step 1 while the store is empty; only the first to reach Step 5
# succeeds, the other two's rechecks both catch the winner's PR.
# ============================================================================
echo ""
echo "--- Scenario 4: three-host interleave -- still exactly one winner ---"
reset_state

for h in host-A host-B host-C; do
    STEP1_H="$(find_open_docs_pr "$GH_READ")"
    if [[ -n "$STEP1_H" ]]; then
        fail "(4) $h's Step 1 check unexpectedly found an open PR before any host has created one"
    else
        pass "(4) $h's Step 1 check finds nothing (store still empty)"
    fi
done

# host-B reaches Step 5 first among the three (arbitrary finish order).
STEP5_H="$(find_open_docs_pr gh)"
n="$(next_pr_number)"; create_pr_entry "$n"
echo "host-B" >> "$CREATED_LOG"
echo "host-B: Step 1 and Step 5 both empty -- created PR #$n" >> "$EVENT_LOG"

# host-A and host-C's Step 5 rechecks both run after host-B's create landed.
for h in host-A host-C; do
    STEP5_H="$(find_open_docs_pr gh)"
    assert_eq "$n" "$STEP5_H" "(4) $h's Step 5 recheck sees host-B's already-created PR and would skip"
done

assert_eq "1" "$(created_count)" "(4) exactly one PR created across a 3-host interleave (not zero, not three)"
assert_eq "host-B" "$(created_contents)" "(4) the surviving create belongs to the single winner (host-B) only"

# ============================================================================
# Scenario 5 (#7354): search-index propagation lag -- the actual #7352/#7353
# shape. Host A creates a PR; the live Pulls List store reflects it
# immediately, but a separate "search index" store (modeling GitHub's
# eventually-consistent search/issues backend) has not been synced yet. The
# PRE-#7354 --search-based recheck (OLD_STEP5_LINE) reads the lagging store
# and comes back empty even though a PR already exists -- reproducing the
# duplicate-create bug. The FIXED recheck (find_open_docs_pr gh) reads the
# live store directly and catches it immediately. Finally, once the search
# index is synced, the OLD line does find the PR too -- confirming this was a
# timing bug in the query shape, not a logic bug in the recheck itself.
# ============================================================================
echo ""
echo "--- Scenario 5: search-index lag reproduces #7352/#7353 with the OLD --search line; the #7354 fix closes it ---"
reset_state
LOOM_TEST_SEARCH_STORE="$STUB_DIR/search-index.json"
export LOOM_TEST_SEARCH_STORE
echo '[]' > "$LOOM_TEST_SEARCH_STORE"

# Host A: Step 1 empty, Step 5 (fixed read) empty -- proceeds to create. The
# live store is updated immediately; the search-index copy is deliberately
# NOT synced (models real propagation lag).
STEP1_H="$(find_open_docs_pr "$GH_READ")"
assert_eq "" "$STEP1_H" "(5) host A's Step 1 check finds nothing"
STEP5_H="$(find_open_docs_pr gh)"
assert_eq "" "$STEP5_H" "(5) host A's Step 5 (fixed, non-search) recheck finds nothing -- proceeds to create"
n="$(next_pr_number)"; create_pr_entry "$n"
echo "host-A" >> "$CREATED_LOG"
echo "host-A: created PR #$n (search index deliberately NOT yet synced)" >> "$EVENT_LOG"

# Host B started before host A's create landed (models the ~2m28s
# #7352/#7353 interleave) and is now at its own Step 5 moment. Run the OLD
# (pre-#7354) --search-based recheck at this exact point: it still returns
# EMPTY, because the search index it reads has not caught up -- reproducing
# the bug that shipped #7352/#7353.
OPEN_DOCS_PR_RECHECK=""; eval "$OLD_STEP5_LINE"
assert_eq "" "$OPEN_DOCS_PR_RECHECK" \
    "(5) OLD --search-based recheck returns EMPTY even though host A already created (unsynced search index) -- reproduces #7352/#7353"

# Now run the FIXED (#7354) recheck at the identical point in the timeline:
# it reads the live store directly and finds host A's PR immediately.
STEP5_H="$(find_open_docs_pr gh)"
assert_eq "$n" "$STEP5_H" \
    "(5) FIXED recheck (plain Pulls List read, client-side head filter) finds host A's PR immediately -- #7354 closes the gap"

# Sync the search index (as GitHub eventually would) and confirm the OLD line
# WOULD have caught the PR once it caught up -- proving this is an
# index-propagation timing bug, not a query-logic bug.
cp "$STORE" "$LOOM_TEST_SEARCH_STORE"
OPEN_DOCS_PR_RECHECK=""; eval "$OLD_STEP5_LINE"
assert_eq "$n" "$OPEN_DOCS_PR_RECHECK" \
    "(5) OLD --search-based recheck DOES find the PR once the search index catches up (confirms lag, not a logic bug)"

unset LOOM_TEST_SEARCH_STORE

# ============================================================================
# Scenario 6 (#15841): a docs PR beyond page one. The store holds 100
# unrelated open heads and the docs PR is row 101 -- the live shape the issue
# reconstructed (position 125 of 155). The PRE-#15841 `--limit 100` lines
# cannot see it; find_open_docs_pr() can, at both steps, and stops paging the
# moment it does. Then the PR lands AFTER a match-free Step 1 and the Step 5
# recheck still catches it before the push.
# ============================================================================
echo ""
echo "--- Scenario 6 (#15841): a docs PR at rank 101 -- invisible to the --limit 100 lines, found by the paged read ---"

# 6a. Reproduce the miss with the pre-#15841 lines.
reset_state
seed_unrelated 100
add_docs_pr 4242
OPEN_DOCS_PR=""; eval "$OLD_STEP1_LINE"
assert_eq "" "$OPEN_DOCS_PR" \
    "(6a) the PRE-#15841 Step 1 line (--limit 100) returns EMPTY with the docs PR at rank 101 -- reproduces the miss"
OPEN_DOCS_PR_RECHECK=""; eval "$OLD_STEP5_LIMIT_LINE"
assert_eq "" "$OPEN_DOCS_PR_RECHECK" \
    "(6a) the PRE-#15841 Step 5 line (--limit 100) misses it too -- both guards were blind past page one"

# 6b. The paged read sees it at both steps, each through its own gh command.
assert_eq "4242" "$(find_open_docs_pr "$GH_READ")" \
    "(6b) find_open_docs_pr via \$GH_READ (Step 1) finds the docs PR at rank 101"
assert_eq "4242" "$(find_open_docs_pr gh)" \
    "(6b) find_open_docs_pr via bare gh (Step 5) finds it too"

# 6c. Early stop: grow the listing to three pages' worth with the match
# still on page 2 -- page 3 is never requested.
append_unrelated 150 10001
: > "$PAGE_LOG"
assert_eq "4242" "$(find_open_docs_pr gh)" "(6c) the paged read still finds the match on page 2 of a 251-row listing"
assert_eq "api:1 api:2" "$(page_requests)" \
    "(6c) early stop: pages 1 and 2 were requested and page 3 never was"

# 6d. A whole tick stops at Step 1: no create, no push, lock released once.
reset_state
seed_unrelated 100
add_docs_pr 4242
OUT="$(run_step1)"
assert_not_contains "$OUT" "STEP1_PASSED" "(6d) Step 1 skips the phase on the page-2 docs PR"
assert_contains "$OUT" "Docs PR #4242 is still open. Skipping document maintenance." \
    "(6d) Step 1's skip names the PR it found beyond page one"
assert_eq "1" "$(lock_release_count)" "(6d) the skip released the lock exactly once"
assert_eq "0" "$(push_count)" "(6d) nothing was pushed"
assert_eq "api:1 api:2" "$(page_requests)" "(6d) Step 1 read page 1, found nothing, and stopped on the match in page 2"

# 6e. Step 1 match-free (a short last page), then the PR lands before Step 5:
# the recheck catches it and the tick never reaches the push.
reset_state
seed_unrelated 100
append_unrelated 50 10001
OUT="$(run_step1)"
assert_contains "$OUT" "STEP1_PASSED" "(6e) Step 1 passes: every page read, match-free"
assert_eq "api:1 api:2" "$(page_requests)" "(6e) Step 1 read to the short last page before calling the listing empty of docs PRs"
assert_eq "0" "$(lock_release_count)" "(6e) a passing Step 1 released nothing -- it hands the lock to the rest of the phase"
add_docs_pr 4242
: > "$PAGE_LOG"
OUT="$(run_step5)"
assert_not_contains "$OUT" "STEP5_PUSHED" "(6e) the Step 5 recheck stops the tick before the push"
assert_contains "$OUT" "#4242 appeared" "(6e) the recheck names the PR that landed since Step 1"
assert_eq "0" "$(push_count)" "(6e) nothing was pushed"
assert_eq "1" "$(lock_release_count)" "(6e) the recheck released the lock exactly once"
assert_eq "api:1 api:2" "$(page_requests)" "(6e) Step 5 started a fresh traversal at page 1 and stopped at the match on page 2"
assert_eq "0" "$(created_count)" "(6e) no PR created"

# ============================================================================
# Scenario 7 (#15841): a match-free listing that spans pages still permits
# creation -- exactly once, after BOTH guards have read to the last page.
# Absence is only established by a short final page, including the empty page
# that follows a listing whose length is an exact multiple of the page size.
# ============================================================================
echo ""
echo "--- Scenario 7 (#15841): a match-free multi-page listing permits exactly one create ---"
reset_state
seed_unrelated 100
append_unrelated 37 10001
simulate_tick host-A
assert_eq "1" "$(created_count)" "(7) created exactly once after a match-free two-page traversal"
assert_eq "1" "$(push_count)" "(7) pushed exactly once"
assert_eq "api:1 api:2 api:1 api:2" "$(page_requests)" \
    "(7) BOTH guards read every page to the short last page before permitting the create"
assert_eq "0" "$(lock_release_count)" "(7) a tick that files a PR releases the lock later, outside the guarded block"

# The next tick now finds that PR -- on page 2 -- and skips.
simulate_tick host-B
assert_eq "1" "$(created_count)" "(7) the next tick sees the new PR where it sits (page 2) and does not create a second one"
assert_grep "host-B: Step 1" "$EVENT_LOG" "(7) ... at Step 1, so Step 5 never ran for it"

# An exactly-full listing: two pages of 100, so the last page is an EMPTY page 3.
reset_state
seed_unrelated 200
simulate_tick host-A
assert_eq "1" "$(created_count)" "(7) an exactly-full listing still ends in a short (empty) page -- absence established, created once"
assert_eq "api:1 api:2 api:3 api:1 api:2 api:3" "$(page_requests)" \
    "(7) the empty third page was read by both guards before absence was declared"

# ============================================================================
# Scenario 8 (#15841): a page that fails to read is "unknown", never
# "absent". With the same 100-row first page and the failure on page 2, each
# guard in turn must stop the tick: no create, no push, lock released.
# ============================================================================
echo ""
echo "--- Scenario 8 (#15841): a failed later page defers -- zero pushes, zero creates, lock released ---"

# 8a. Step 1: page 2 fails.
reset_state
seed_unrelated 100
append_unrelated 37 10001
export LOOM_TEST_FAIL_PAGE=2
r="$(find_open_docs_pr "$GH_READ" 2>/dev/null)"; rc=$?
assert_eq "1" "$rc" "(8a) find_open_docs_pr exits 1 when a page fails"
assert_eq "" "$r" "(8a) ... and prints nothing (an unread page is not 'absent')"
: > "$PAGE_LOG"
OUT="$(run_step1)"
assert_not_contains "$OUT" "STEP1_PASSED" "(8a) Step 1 does not proceed on a failed page"
assert_contains "$OUT" "a page failed" "(8a) Step 1 says the listing could not be read"
assert_contains "$OUT" "Deferring document maintenance" "(8a) Step 1 defers rather than treating the gap as 'no docs PR open'"
assert_contains "$OUT" "HTTP 502" "(8a) the underlying page error is not swallowed -- the cause is visible next to the deferral"
assert_eq "1" "$(lock_release_count)" "(8a) the deferral released the lock exactly once"
assert_eq "0" "$(push_count)" "(8a) nothing was pushed"
assert_eq "api:1 api:2" "$(page_requests)" "(8a) Step 1 read page 1, hit the failure on page 2, and stopped there"

# 8b. Step 5: page 2 fails after a clean Step 1.
unset LOOM_TEST_FAIL_PAGE
: > "$PAGE_LOG"
: > "$LOCK_LOG"
OUT="$(run_step1)"
assert_contains "$OUT" "STEP1_PASSED" "(8b) Step 1 completes cleanly while every page is readable"
export LOOM_TEST_FAIL_PAGE=2
OUT="$(run_step5)"
assert_not_contains "$OUT" "STEP5_PUSHED" "(8b) the Step 5 recheck does not reach the push on a failed page"
assert_contains "$OUT" "Could not re-read" "(8b) the recheck says the listing could not be re-read"
assert_eq "0" "$(push_count)" "(8b) zero pushes"
assert_eq "1" "$(lock_release_count)" "(8b) the lock was released exactly once -- by the recheck (the clean Step 1 released nothing)"
assert_eq "api:1 api:2 api:1 api:2" "$(page_requests)" \
    "(8b) Step 1 read both pages; Step 5 restarted at page 1 and failed on page 2"
assert_eq "0" "$(created_count)" "(8b) no PR created"

# 8c. A failure on the very page that holds the match is still "unknown",
# not "found": the helper never reports a match it did not read.
reset_state
seed_unrelated 100
add_docs_pr 4242
export LOOM_TEST_FAIL_PAGE=2
r="$(find_open_docs_pr gh 2>/dev/null)"; rc=$?
assert_eq "1" "$rc" "(8c) a failed page exits 1 even when the match sits on it"
assert_eq "" "$r" "(8c) ... with nothing printed -- unknown, never a half-read 'found'"

# 8d. Whole tick: a Step 1 failure never reaches Step 5 at all.
: > "$PAGE_LOG"
simulate_tick host-A
assert_eq "api:1 api:2" "$(page_requests)" "(8d) Step 5 never ran after Step 1's failed page"
assert_eq "0" "$(created_count)" "(8d) no PR created"
assert_grep "host-A: Step 1" "$EVENT_LOG" "(8d) the tick was stopped at Step 1"
unset LOOM_TEST_FAIL_PAGE

# ============================================================================
# Scenario 9 (#15863): Step 5's recheck in a shell that never saw Step 1's
# helper. Steps 1-5 run as separate Bash invocations (guide.md's own Step 1
# lock note), so Step 5 cannot count on a function Step 1's fence defined.
# Before #15863 the recheck called it anyway: the call exited 127, the "a
# page failed" branch fired, and the deferral blamed the forge -- fail-closed
# (nothing pushed, lock released), but pointing whoever read the log at the
# wrong cause while document maintenance quietly never filed a PR again. This
# harness used to hide that by eval'ing the one definition into its own shell
# and running both blocks there.
# ============================================================================
echo ""
echo "--- Scenario 9 (#15863): Step 5 without Step 1's helper -- defers, naming the helper, not a failed page ---"

# 9a. The definition never reached this shell. The guard must stop the tick
# BEFORE the forge read: no page requested, nothing pushed or created, the
# lock released exactly once, and the message names find_open_docs_pr() --
# never "a page failed", the recheck branch this path must not reach.
reset_state
OUT="$(run_step5_fresh)"
assert_not_contains "$OUT" "STEP5_PUSHED" "(9a) Step 5 does not reach the push when find_open_docs_pr() is not defined"
assert_contains "$OUT" "find_open_docs_pr() is not defined" "(9a) the deferral names the missing helper (#15863)"
assert_not_contains "$OUT" "a page failed" "(9a) the deferral is NOT misreported as a failed page"
assert_not_contains "$OUT" "Could not re-read" "(9a) the recheck's own could-not-re-read branch never fired"
assert_eq "" "$(page_requests)" "(9a) the forge was never asked for a page -- declare -F ran before the call"
assert_eq "0" "$(push_count)" "(9a) zero pushes"
assert_eq "0" "$(created_count)" "(9a) zero creates"
assert_eq "1" "$(lock_release_count)" "(9a) the lock was released exactly once"

# 9b. Step 5's fence brought its own copy -- and ONLY its own: this shell
# never saw Step 1's definition. The recheck proceeds exactly as before.
reset_state
OUT="$(run_step5_fresh "$FIND_SRC_STEP5")"
assert_contains "$OUT" "STEP5_PUSHED" "(9b) with Step 5's own copy of the definition, the recheck stands on its own and reaches the push"
assert_eq "api:1" "$(page_requests)" "(9b) the recheck read the (empty, one-page) listing through the Step 5 copy"
assert_eq "1" "$(push_count)" "(9b) pushed exactly once"
assert_eq "0" "$(lock_release_count)" "(9b) a passing recheck releases nothing -- the lock is handed on to the push and the create, as in Scenario 7"

# ============================================================================
echo ""
echo "================================"
echo "Tests run:    $TESTS_RUN"
echo -e "Tests passed: ${GREEN}${TESTS_PASSED}${NC}"
if ((TESTS_FAILED > 0)); then
    echo -e "Tests failed: ${RED}${TESTS_FAILED}${NC}"
    exit 1
fi
echo "All tests passed"
exit 0
