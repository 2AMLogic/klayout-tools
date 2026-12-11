<!-- loom-managed-skill -->
<!-- GENERATED FILE — DO NOT EDIT DIRECTLY.
     Produced by `loom-daemon generate-agent-skills` from
     defaults/.claude/commands/loom/champion-pr-merge.md for skill loom-champion.
     See runtime-adapters.md §5. To change this file, edit the source above
     and re-run the generator; CI (`loom-daemon generate-agent-skills
     --check`) fails if this file is stale. -->

> **Part 9 of 12** of [`champion-pr-merge.md`](./champion-pr-merge.md).

### Step 2: Add Pre-Merge Comment

Before merging, add a comment documenting why the PR is safe to auto-merge.

**This comment is the merge's provenance record, and posting it is a
precondition of Step 3 — not a courtesy.** Every fleet agent acts under the
operator's forge identity, so `mergedBy` cannot tell a Champion merge from a
human one, and `merge-pr.sh` is shared, identity-agnostic infrastructure that
posts nothing naming an actor. The one durable signal is this comment. Therefore:

- **Never call `merge-pr.sh` in a pass where this comment did not post
  successfully.** If `post-comment.sh` fails, skip the PR and retry next tick — an
  un-narrated merge is worse than a late one.
- **A merged PR with no `*Automated by Champion role*` pre-merge comment was not
  merged by Champion.** That inference is only sound if this step is
  unconditional, which is why it has no skip path.
- **If the PR ever carried a merge-risk hold** (`PRIOR_HOLD=true` from criterion
  `merge-risk`'s sticky-hold precheck), this comment must additionally carry the
  `HOLD_REVERSAL_BLOCK` built there. That block is never suppressed by the
  hold-notice idempotency guard — see "Sticky holds" (#4742).
- **If the PR cleared `merge-risk` via self-release** (`SELF_RELEASE=true`,
  #12950/#16697), `SELF_RELEASE_BLOCK` must contain the standalone marker and
  this decision’s score and threshold. Calibration reads the first confidence
  line in `PRE_MERGE_BODY`, so put the current block before the reversal and
  verify that the assembled comment reports the same line before posting.
  A failed check holds the PR before posting or merging. Only a self-release
  may post a standalone self-release marker.

**Every bullet below is a claim about a specific criterion's result, not
boilerplate praise — only write it if that criterion's check-loop actually ran
in Step 1 of *this* pass and produced that result.** In particular, "No
critical files modified" must only appear if the `critical-files` criterion's `for file in
$FILES` loop (paginated file list) just executed to completion with zero
matches, and "No merge conflicts" only if the `mergeable` criterion's `mergeable` check
just returned `MERGEABLE` — never restate either from memory, from a stale
prior pass, or as a template fill-in. This is a direct regression guard for
#4613 (PR #4611 incident): a Champion pass claimed "no critical-file changes"
in a comment without the check having actually run against the full file
list.

```bash
PR_NUMBER=$1

# "0. PR facts", NOT "$GH_READ": each bullet below claims a result from THIS
# pass; a cached answer is restating from memory (#4613, "Cached forge reads").
CHAMPION_KEY=$(git rev-parse --path-format=absolute --git-common-dir | sha256sum | cut -c1-12)
PR_DATA=$(cat "/tmp/loom-champion/$CHAMPION_KEY/facts-pr-$PR_NUMBER.json")
ADDITIONS=$(printf '%s\n' "$PR_DATA" | jq -r '.additions')
DELETIONS=$(printf '%s\n' "$PR_DATA" | jq -r '.deletions')
TOTAL_LINES=$((ADDITIONS + DELETIONS))

UPDATED_AT=$(printf '%s\n' "$PR_DATA" | jq -r '.updatedAt')
UPDATED_TS=$(date -u -j -f "%Y-%m-%dT%H:%M:%SZ" "$UPDATED_AT" +%s 2>/dev/null || \
             date -d "$UPDATED_AT" +%s 2>/dev/null)
NOW_TS=$(date +%s)
HOURS_AGO=$(( (NOW_TS - UPDATED_TS) / 3600 ))

# CI re-read fresh, never the ci-green criterion's result reused. read_ci_checks() is ci-green's:
# NO_CHECKS is "true" only on the confirmed no-checks signature (#6211).
read_ci_checks "$PR_NUMBER"
if [ "$NO_CHECKS" = "true" ]; then
  CI_STATUS="No CI checks required"
elif [ "$NO_CHECKS" = "unknown" ]; then
  # Unreachable (ci-green already SKIPs an ambiguous read); fail closed regardless.
  echo "ERROR: CI status re-read came back ambiguous after the ci-green criterion already passed — do not merge this pass; skip and retry next tick" >&2
  exit 1
else
  CI_STATUS="All CI checks passing"
fi

# Critical-file bullet (#13031): from the `critical-files` criterion's CRITERION3_WAIVER_* only.
# A waiver names the class, scope and files and carries a greppable marker; no
# waiver keeps the unchanged text. Never write "No critical files modified" when
# CRITERION3_WAIVER_ID is set.
if [ -n "${CRITERION3_WAIVER_ID:-}" ]; then
  CRITICAL_BULLET="Critical-file check (#3) waived by standing authorization class \`$CRITERION3_WAIVER_ID\` (scope: $CRITERION3_WAIVER_SCOPE) — waived files: $CRITERION3_WAIVED_FILES
<!-- champion:critical-file-waiver class=$CRITERION3_WAIVER_ID -->"
elif [ -n "${CRITERION3_PROTECTED_FILES:-}" ]; then
  # #16712: admitted by the protected-merge safeguards, not waived by a class.
  CRITICAL_BULLET="Critical-file check (#3) passed by the protected-merge safeguards (#16712) — files: $CRITERION3_PROTECTED_FILES"
else
  CRITICAL_BULLET="No critical files modified"
fi

# Resync waiver bullet (#13096): only when resync_waiver_eval returned ELIGIBLE in this pass.
RESYNC_BULLET=""
if [ "${RESYNC_WAIVER_RESULT:-}" = "ELIGIBLE" ]; then
  RESYNC_BULLET="- Kept-set hold waived (#13096, #13435): resync / Repo Skills bump PR, every kept-set file byte-matches upstream tag \`$RESYNC_WAIVER_TAG\` (blob SHAs):
$(printf '%s' "$RESYNC_WAIVER_RECORD" | sed 's/^/  - /')
<!-- champion:resync-waiver tag=$RESYNC_WAIVER_TAG -->"
fi

# $HOLD_REVERSAL_BLOCK (the merge-risk criterion's sticky-hold precheck): empty when never
# held, mandatory when this merge reverses a prior hold (#4742).
# $SELF_RELEASE_BLOCK (the `merge-risk` criterion's "Self-release", #12950): empty unless
# Champion cleared the merge-risk judgment on its own confidence.
# $PROTECTED_MERGE_BLOCK (#16712): empty unless the protected-merge safeguards admitted a
# kept-set or critical-file PR; it names the evidence and the post-merge revert watch.
PRE_MERGE_BODY=$(cat <<EOF
**Champion Auto-Merge**

This PR meets all safety criteria for automatic merging:

- Judge approved (\`loom:pr\` label)
- Merge-risk judgment passed: <ONE_LINE_RATIONALE — e.g. "diff is tests plus one self-contained module; no high-blast-radius surface; fully revertable">
- Diff size: $TOTAL_LINES lines (+$ADDITIONS/-$DELETIONS) — informational, not a gate
- $CRITICAL_BULLET
${RESYNC_BULLET:+$RESYNC_BULLET
}- No merge conflicts
- Updated recently ($HOURS_AGO hours ago)
- $CI_STATUS

${SELF_RELEASE_BLOCK:-}
$HOLD_REVERSAL_BLOCK
${PROTECTED_MERGE_BLOCK:-}
**Proceeding with merge...** If this was merged in error, you can revert with:
\`git revert -m 1 <merge-sha>\`

---
*Automated by Champion role*
EOF
)

# A quoted prior assessment must never supply the current release record (#16697).
if ! jq -Rse -L ./.loom/scripts/lib --arg self_release "${SELF_RELEASE:-false}" --arg block "${SELF_RELEASE_BLOCK:-}" \
    'include "champion-self-release-record"; can_post($self_release; $block)' \
    <<<"$PRE_MERGE_BODY" >/dev/null; then
  echo "Self-release record incomplete or unauthorized for #$PR_NUMBER — holding, NOT posting or merging" >&2
  exit 1
fi

./.loom/scripts/post-comment.sh "$PR_NUMBER" --pr --body "$PRE_MERGE_BODY" || {
  # Provenance is a precondition, not a courtesy: no comment, no merge.
  # In a batch loop: `continue`. In a single-PR invocation: exit without merging.
  echo "Pre-merge comment failed for #$PR_NUMBER — NOT merging this pass"
  exit 1
}

# loom:blocked removal (#5502, #11861), the reversal companion to criterion
# merge-risk's hold label add. Gated on the SAME $HOLD_REVERSAL_BLOCK just posted
# (non-empty only on a genuine release), so it fires exactly in the
# reversal-comment pass. merge-pr.sh refuses loom:pr + loom:blocked (#8112),
# so the label must be off before Step 3. The park record stays in the body.
if [ -n "$HOLD_REVERSAL_BLOCK" ]; then
  if gh pr edit "$PR_NUMBER" --remove-label "loom:blocked" 2>/dev/null; then
    RELEASE_FAILED=""
  else
    RELEASE_FAILED="--failed"
  fi
  # #12665: journal the release as a `hold.transition` (no forge write; a no-op
  # outside a role tick). $HOLD_AT is the hold's own timestamp from the precheck.
  loom-daemon park-record released --pr "$PR_NUMBER" --entered-at "${HOLD_AT:-}" \
    $RELEASE_FAILED >/dev/null 2>&1 || true
fi
"$GH_READ" --clear-cache   # your own write must not be masked by your own cache
```

### Step 3: Merge the PR

**Ordering invariant**: Step 2's comment is on the PR before this runs.

**Protected merge (#16712)**: when this pass admitted the PR through the protected-merge safeguards (`PROTECTED_MERGE_RESULT=ADMIT`), prefix this block with `EXPECTED_HEAD=<PROTECTED_MERGE_HEAD>`. The admission, the two Judge approvals and the revert-watch registration are for that head only; the pin makes the direct merge (`--expected-head`) and the queue handoff (`--approved-sha`) refuse anything pushed after it.
`merge-pr.sh` names no actor, so a merge without Step 2 looks like a human ran
it (#4742).

**Timeout (#9096)**: run this block under a **120000 ms** Bash-tool timeout.
`merge-pr.sh` waits on no checks (#12063), so it returns in seconds; a tool
timeout would leave Step 2's "Proceeding with merge..." as the PR's last word.

```bash
PR_NUMBER=$1

echo "Attempting to merge PR #$PR_NUMBER..."

# On main, so .loom/scripts/merge-pr.sh exists (#2289)
git checkout main 2>/dev/null || true

# `--pr N` (#11859): a live pin means this block MUST set EXPECTED_HEAD=<sha>. Live: <60 min old, or <24h while its step's agent runs (#11902).
CHAMPION_KEY=$(git rev-parse --path-format=absolute --git-common-dir | sha256sum | cut -c1-12)
PF="/tmp/loom-champion/$CHAMPION_KEY/pin-pr-$PR_NUMBER"; PIN=; PIN_PID=; { read -r PIN PIN_PID < "$PF"; } 2>/dev/null
{ [ -n "$(find "$PF" -mmin -60)" ] || { [ "${PIN_PID:-0}" -gt 1 ] && kill -0 "$PIN_PID" && [ -n "$(find "$PF" -mmin -1440)" ]; } || PIN=; } 2>/dev/null
if [ -n "$PIN" ] && [ "${EXPECTED_HEAD:-}" != "$PIN" ]; then MERGE_RC=9; echo "CHAMPION-PIN-MISSING pr=$PR_NUMBER: set EXPECTED_HEAD=$PIN in this block; not merging";
# #11932: only `state=clear` (or exit 2: a daemon older than the verb) merges.
elif HC=$(loom-daemon champion-hold classify --pr "$PR_NUMBER" 2>/dev/null); case "$? $HC" in "0 "*" state=clear "*|"2 ") false ;; esac; then MERGE_RC=10; echo "CHAMPION-HOLD-SKIP pr=$PR_NUMBER: ${HC:-unreadable}; not merging"
# #13321: a released critical-file handoff is pinned to the released head; a moved or unreadable head enqueues nothing.
elif [ "${CF_HANDOFF:-0}" = 1 ] && [ "$(gh pr view "$PR_NUMBER" --json headRefOid -q .headRefOid 2>/dev/null)" != "${CF_HANDOFF_SHA:-unset}" ]; then MERGE_RC=9; echo "CHAMPION-HANDOFF-HEAD-MOVED pr=$PR_NUMBER: head != ${CF_HANDOFF_SHA:-unset}; not enqueued"; else
# Queue mode (#10256): only a DIRECT first stdout line + rc 0 falls through.
HEAD_SHA=${EXPECTED_HEAD:-$(gh pr view "$PR_NUMBER" --json headRefOid -q .headRefOid)}
[ "${CF_HANDOFF:-0}" = 1 ] && HEAD_SHA=$CF_HANDOFF_SHA   # #13321: the released head, nothing else
QE=$(mktemp); QOUT=$(loom-daemon forge merge-queue step "$PR_NUMBER" \
  --approved-sha "$HEAD_SHA" 2>"$QE"); QRC=$?; QWHY=$(head -n1 "$QE"); rm -f "$QE"
MERGE_RC=0; QCOMPAT=
case "${QOUT%%$'\n'*}" in LOOM-MERGE-QUEUE-DIRECT*) [ "$QRC" -eq 0 ] || MERGE_RC=7 ;; *) MERGE_RC=7 ;; esac
# #13321: a released critical-file PR (CF_HANDOFF=1, pinned to CF_HANDOFF_SHA) goes ONLY to the queue; direct/compat never merges it.
if [ "${CF_HANDOFF:-0}" = 1 ]; then
  case "${QOUT%%$'\n'*}" in LOOM-MERGE-QUEUE-DIRECT*) MERGE_RC=7; echo "CHAMPION-HANDOFF-NOT-QUEUE pr=$PR_NUMBER: critical-file release is the operator's merge in direct mode" ;; esac
fi
# #10628: a daemon without `step` merges directly only on PROVEN direct mode:
# its own `mode` says direct, or it predates merge modes (no `merge-queue`).
case "$QRC|$QOUT|$QWHY" in
  "2||error: unrecognized subcommand 'step'") QMODE=$(loom-daemon forge merge-queue mode 2>/dev/null) &&
    [ "${QMODE%% source=*}" = "merge-queue: mode=direct" ] && QCOMPAT=1 ;;
  "2||error: unrecognized subcommand 'merge-queue'") QCOMPAT=1 ;;
esac
[ -n "$QCOMPAT" ] && [ "${CF_HANDOFF:-0}" != 1 ] && { MERGE_RC=0; echo "LOOM-MERGE-QUEUE-COMPAT pr=$PR_NUMBER: $QWHY; direct mode proven, pre-#10256 merge"; }
case "$MERGE_RC ${QOUT%%$'\n'*}" in "0 "*) ;; # direct: merge-pr.sh below
  "7 LOOM-MERGE-QUEUE-"QUEUED*|"7 LOOM-MERGE-QUEUE-"DROPPED*|"7 LOOM-MERGE-QUEUE-"HANDED-OFF*|\
  "7 LOOM-MERGE-QUEUE-"MERGED*) echo "$QOUT (rc=$QRC)" ;; # queue protocol working: silent
  # #16588: this session's checkout cannot resolve or probe the status broker the repository requires — a placement miss. Nothing was granted, posted or enqueued, and the PR is not the problem: no PR notice. Single-PR step: outcome=requeued reason=broker_unavailable.
  "7 LOOM-MERGE-QUEUE-REFUSED pr=$PR_NUMBER reason=broker_unavailable") MERGE_RC=7; echo "CHAMPION-MERGE-QUEUE-BROKER-UNAVAILABLE pr=$PR_NUMBER: $(printf '%s' "$QOUT" | head -n2 | tr '\n' ' ')(rc=$QRC)" ;;
  *) QWHY="$(printf '%s' "$QOUT" | head -n2 | tr '\n' ' ')$QWHY (rc=$QRC)" # a stall: surface it, 1 notice/head+reason
     QH=$(printf '%s' "$QWHY" | cksum | cut -d' ' -f1) # a changed reason on the same head posts a new notice (#13357)
     echo "CHAMPION-MERGE-QUEUE-STALL pr=$PR_NUMBER: $QWHY"; QM="<!-- champion:merge-queue-stall pr=$PR_NUMBER sha=$HEAD_SHA why=$QH -->"
     gh pr view "$PR_NUMBER" --json comments -q '.comments[].body' 2>/dev/null | grep -qF "$QM" || gh pr comment "$PR_NUMBER" \
       --body "**Champion: merge blocked** by \`forge merge-queue step\`: \`$QWHY\`. Not merged, still approved, retried next pass. \`unrecognized subcommand\`: upgrade \`loom-daemon\`.

$QM" >/dev/null ;;
esac
fi

# Forge-API merge: one call, head-SHA precondition (#5579). No wait, no re-date (#12063): GitHub gates required checks.
[ "$MERGE_RC" -eq 0 ] && { \
  ./.loom/scripts/merge-pr.sh "$PR_NUMBER" --auto ${EXPECTED_HEAD:+--expected-head "$EXPECTED_HEAD"} || MERGE_RC=$?; }

if [ "$MERGE_RC" -eq 7 ] || [ "$MERGE_RC" -eq 3 ] || [ "$MERGE_RC" -eq 4 ] || [ "$MERGE_RC" -eq 5 ] || [ "$MERGE_RC" -eq 8 ] || [ "$MERGE_RC" -eq 9 ] || [ "$MERGE_RC" -eq 10 ]; then
  # Not failures: nothing merged, no "Merge Failed" comment. See "exit codes 3-7".
  echo "PR #$PR_NUMBER not merged this pass (exit $MERGE_RC) — re-queuing instead of failing"
elif [ "$MERGE_RC" -ne 0 ]; then
  echo "Merge failed for PR #$PR_NUMBER"
  # Post the once-per-head failure comment (Error Handling)
fi

# Completion sentinel — keep LAST. A killed call never reaches it, so its
# ABSENCE is the only evidence that no MERGE_RC was evaluated (#9096).
echo "CHAMPION-MERGE-OUTCOME pr=$PR_NUMBER rc=$MERGE_RC"
```

**No `CHAMPION-MERGE-OUTCOME` line** (timed out, killed, empty) means the
outcome is **unknown**: neither failure nor re-queue. Never infer `MERGE_RC`;
re-read the PR (a killed call may have merged and lost only its report), then
go to "No exit code at all" in "Error Handling".

### Step 3.5: Rebase conflicting Dependabot siblings (#12948)

Only after Step 3 printed `CHAMPION-MERGE-OUTCOME ... rc=0` for a PR authored by
`dependabot[bot]`. Sibling bumps in one repo conflict on the lockfile once the
first merges; Dependabot rebases on request. Comment `@dependabot rebase` once
on each open Dependabot PR that now reports a conflict. Nothing else: do not
touch labels, do not push, do not merge them here. They re-enter the ordinary
evaluation when they come back green. If `main` goes red after a Dependabot
merge, that is Auditor or Builder work (revert or fix forward); it is not a
reason to pre-hold the next bump.

```bash
PR_NUMBER=$1
AUTHOR=$(gh api "repos/{owner}/{repo}/pulls/$PR_NUMBER" --jq '[.user.login, .user.type] | join(" ")' 2>/dev/null)
if [ "$AUTHOR" = "dependabot[bot] Bot" ]; then
  gh api "repos/{owner}/{repo}/pulls?state=open&per_page=100" --paginate \
    --jq '.[] | select(.user.login == "dependabot[bot]" and .user.type == "Bot") | .number' 2>/dev/null |
  while read -r SIB; do
    [ "$SIB" = "$PR_NUMBER" ] && continue
    # `mergeable` is computed lazily: null = not yet known, so skip it this pass.
    [ "$(gh api "repos/{owner}/{repo}/pulls/$SIB" --jq '.mergeable' 2>/dev/null)" = "false" ] || continue
    MARK="<!-- champion:dependabot-rebase pr=$SIB after=$PR_NUMBER -->"
    gh api "repos/{owner}/{repo}/issues/$SIB/comments" --paginate --jq '.[].body' 2>/dev/null | grep -qF "$MARK" && continue
    ./.loom/scripts/post-comment.sh "$SIB" --pr --body "@dependabot rebase

Champion: #$PR_NUMBER merged and this bump now conflicts. Requesting a rebase.

$MARK"
  done
fi
```

### Step 3b: Close Superseded Resync PRs (#12945)

When the PR just merged is a `chore(loom): resync installed Loom to vY` PR, every other open resync PR
in this repo for a lower version is superseded by it. Close each with a comment. A title that does not
parse as `X.Y.Z` is left alone; a failed read or close skips that PR (best effort, never blocks Step 4).

```bash
MERGED_TITLE=$(gh api "repos/{owner}/{repo}/pulls/$PR_NUMBER" --jq '.title' 2>/dev/null) || MERGED_TITLE=""
if [[ "$MERGED_TITLE" =~ ^chore\(loom\):\ resync\ installed\ Loom\ to\ v([0-9]+\.[0-9]+\.[0-9]+)$ ]]; then
  NEW_VER="${BASH_REMATCH[1]}"
  while IFS=$'\t' read -r OLD_PR OLD_TITLE; do
    [ -n "$OLD_PR" ] && [ "$OLD_PR" != "$PR_NUMBER" ] || continue
    [[ "$OLD_TITLE" =~ ^chore\(loom\):\ resync\ installed\ Loom\ to\ v([0-9]+\.[0-9]+\.[0-9]+)$ ]] || continue
    OLD_VER="${BASH_REMATCH[1]}"
    [ "$OLD_VER" != "$NEW_VER" ] && [ "$(printf '%s\n%s\n' "$OLD_VER" "$NEW_VER" | sort -V | head -1)" = "$OLD_VER" ] || continue
    ./.loom/scripts/post-comment.sh "$OLD_PR" --pr --body "Champion: closing as superseded by #$PR_NUMBER (resync to v$NEW_VER merged; this PR targets v$OLD_VER).

<!-- champion:resync-superseded by=$PR_NUMBER -->" || continue
    gh pr close "$OLD_PR" >/dev/null 2>&1 || true
  done < <(gh pr list --state open --limit 100 --json number,title --jq '.[] | [.number, .title] | @tsv' 2>/dev/null)
fi
```

### Step 4: Issue closure is the daemon's; Champion only reads (#14905)

**Champion no longer closes, reopens, or holds a linked issue.** The daemon's
merge-observation pass (`loom-daemon`, `claim_reconciliation/pass_loop/merge_observation.rs`,
#14902) does everything this step used to do, for **any** merge — this one, a
queue merge, or one made on the forge — from a record pinned under
`.loom/state/merge-bookkeeping/pr-<N>.json`, within one reconciliation tick:

- the **Out-of-Band Acceptance-Criteria Gate** below (`champion.outOfBandAcGate`
  honored, current-head `loom:ac-verified` evidence, the `champion:ac-hold`
  notice posted once per `(PR, head)`, `loom:operator` added, and a close GitHub
  already made undone);
- the negated-reference reopen (#1057), only for an issue **this** merge closed (#8942);
- the belt-and-suspenders close of a linked issue that is still open;
- the partial-increment reset, branch-derived close and closed-issue strip that
  `merge-pr.sh` used to run, in their original order.

Do not duplicate any of it here. A second writer would race the daemon's
once-per-merge comment dedupe and its reopened-after-merge check.

**Before unblocking dependents, check which linked issues are ready.** GitHub can
already show an issue as closed while the daemon still has to reopen it for
unverified acceptance criteria or a negated-only reference (#1057). Read the
merged PR and its merge commit once, then check each target before Step 5.

```bash
PR_NUMBER=$1

# `champion.outOfBandAcGate` (#12703): only an explicit boolean `false` turns the
# gate off; absent, unreadable, a missing verb or any non-boolean value keeps it ON.
ac_gate_enabled() {
  local out
  command -v loom-daemon >/dev/null 2>&1 || return 0
  out=$(loom-daemon config get champion.outOfBandAcGate --json 2>/dev/null) || return 0
  printf '%s' "$out" | jq -e '.found == true and .value == false' >/dev/null 2>&1 && return 1
  return 0
}

source "$(git rev-parse --show-toplevel)/.loom/scripts/lib/forge-helpers.sh"
forge_detect
LINKED_ISSUES=$(forge_pr_close_targets "$PR_NUMBER")
[ -z "$LINKED_ISSUES" ] && { echo "No linked issues found in PR body"; exit 0; }

READY_TO_UNBLOCK=""
# A failed read leaves the readiness list empty. An empty PR body is valid:
# the squash commit alone can say "does not fix #N".
REPO=$(forge_get_repo_nwo) || exit 1
PR_JSON=$(forge_get_pr "$REPO" "$PR_NUMBER") || exit 1
HEAD_SHA=$(jq -er '.head.sha | strings | select(length > 0)' <<<"$PR_JSON") || exit 1
MERGE_SHA=$(jq -er 'select(.merged == true) | .merge_commit_sha | strings | select(length > 0)' <<<"$PR_JSON") || exit 1
PR_BODY=$(jq -er '(.body // "") | strings' <<<"$PR_JSON") || exit 1
if [ "$FORGE_TYPE" = gitea ]; then
  COMMIT_JSON=$(gitea_api GET "repos/$REPO/git/commits/$MERGE_SHA") || exit 1
else
  COMMIT_JSON=$(gh api "repos/$REPO/commits/$MERGE_SHA") || exit 1
fi
MERGE_MESSAGE=$(jq -er '.commit.message | strings' <<<"$COMMIT_JSON") || exit 1

for issue in $LINKED_ISSUES; do
  REF_RC=0
  loom-daemon merge-pr-refs has-unnegated-closing-ref --issue "$issue" <<<"$PR_BODY"$'\n'"$MERGE_MESSAGE" || REF_RC=$?
  # 3 means no textual match, e.g. a Development sidebar link. Only a
  # readable, non-negated target may use GitHub's current CLOSED state.
  case "$REF_RC" in 0|3) ;; *) continue ;; esac
  if ac_gate_enabled; then
    # Read-only classifier. 0 CLEAR / 10 NO-AC / 11 SATISFIED pass; 12 UNVERIFIED,
    # 13 STALE-MARKER and 1 ERROR do NOT ("could not run" is not "criteria met").
    AC_RC=0
    ./.loom/scripts/classify-ac-verification.sh --issue "$issue" --pr "$PR_NUMBER" --head-sha "$HEAD_SHA" >/dev/null || AC_RC=$?
    case "$AC_RC" in 0|10|11) ;; *) echo "Issue #$issue: AC gate not cleared (exit $AC_RC) — NOT unblocking dependents (the daemon holds on 12/13; on 1 it defers and retries)"; continue ;; esac
  fi
  # Read the live state for this unblocking decision.
  if [ "$(forge_get_issue_state "$REPO" "$issue")" = "CLOSED" ]; then READY_TO_UNBLOCK="$READY_TO_UNBLOCK $issue"; fi
done
# Step 5 runs only for $READY_TO_UNBLOCK. An issue still OPEN or skipped above is
# picked up on a later pass, once the daemon has finished with it or a human has
# cleared the hold.
```

#### Out-of-Band Acceptance-Criteria Gate (#6883)

**The incident this closes.** In a consumer repo an input filter silently dropped
items — nothing errored, so a filtered run and a genuinely empty one looked
identical. The issue's acceptance criteria therefore named an explicit
end-to-end step: *"confirm the dropped item is processed (or explicitly rejected
on the merits) on the next real run — the current failure is invisible, and a fix
that cannot be observed to work is not verified."* A PR was opened, unit tests
passed, Judge approved, Champion merged and auto-closed the issue. **The fix did
not work.** It rested on a wrong assumption about what the external source
returns; the regression test passed because its fixture *fabricated* the source
payload the fix assumed. Nobody performed the step the AC named, and nothing in
the pipeline noticed it had not been performed. The shape generalizes: any issue
of the form "X was silently missed / dropped / not observed" has it, because the
thing to verify is an **absence**, and an absence is exactly what a unit test
cannot distinguish from a correctly-passing filter.

**Per-repo switch: `champion.outOfBandAcGate` (#12703).** Boolean, **absent =
`true`** (the gate as described below). A repo that tests on its live deployment
and does not want a human hold waiting on a confirmation of a real run sets it
`false` through the normal config tiers (for the fleet state store: the repo's override
in `fleet.yml`; no new plumbing, same resolution as `champion.standingAuthorizations`).
First use case: 2AMLogic/loom-ui. With `false`, neither Step 4's read-only
check nor the daemon's merge-observation pass runs the classifier or the hold for
any linked issue: no
`loom:operator` is added for an out-of-band criterion and the issue closes as
normal. Only an explicit boolean `false` disables the gate; absent, unreadable,
a missing `loom-daemon config` verb or a non-boolean value (including the
string `"false"`) leaves it on. The gate text below stays in this file and is
inert when the switch is off.

**What the gate does.** `./.loom/scripts/classify-ac-verification.sh` reads the
linked issue's body, extracts its acceptance-criteria checklist, classifies each
item, and looks for an evidence marker. It is the enforcement side of the
contract this subsection states; keep the two in sync.

**1. Locating the checklist — AC headings only.** An acceptance-criteria
checklist is every markdown task-list item (`- [ ]` / `- [x]` / `* [ ]`) under a
heading whose text contains **"acceptance criteria"** (case-insensitive) — which
covers every heading this fleet emits: `## Acceptance Criteria`, `## Suggested
acceptance criteria`, `### Sharpened Acceptance Criteria`. The section ends at
the next heading of any level. A criterion's text is its bullet plus its wrapped
continuation lines, joined into one line.

`## Test Plan` and `## Dependencies` checklists are deliberately **not** swept.
Test-plan execution is Judge's, and its posture there is explicitly non-blocking
([Test Plan Execution](../../loom-judge/references/judge-evaluation.md#test-plan-execution)); folding it in here would hold issues on steps
this gate has no standing to gate. **An issue with no AC heading at all yields no
items (exit `10`) and the issue is handled exactly as it was before this gate existed**
— that is the common case and it must stay a no-op.

**2. Classifying each item — a fixed phrase vocabulary, not judgment.** An item
requires **out-of-band verification** when it contains one of these
instruction-shaped fragments (case-insensitive, anchored with a leading word
boundary inside the joined criterion — `Production run:` matches but
`reproduction run` does not, #13900; the script's `OUT_OF_BAND_PHRASES` array,
matched in declared order so the
reported phrase is deterministic). Everything else is CI-checkable.

| Failure shape | Phrases |
|---|---|
| Requires a **live external source** | `live verification`, `live run`, `live source`, `live site`, `against the live`, `against production`, `production run`, `real response`, `real page`, `real api` |
| Requires a **real scheduled run** | `real run`, `next run`, `scheduled run`, `cron run` |
| Requires an **observation over time** | `over the next`, `observed over`, `observe over`, `over a period`, `in the wild` |
| **Explicitly declared** out-of-band / manual | `out-of-band`, `out of band`, `manual verification`, `manually verify`, `verify manually`, `manually confirm` |

Bare words are deliberately **excluded**: `live` ("live reload"), `real`
("real-world example"), `run` ("run the test suite"), `verify` ("verify the
output"), `production` ("production build"), `manual`, `observe`, and
`end-to-end` (an end-to-end *test* is ordinarily CI-checkable). Each appears in
ordinary acceptance-criteria prose constantly, so a bare-substring vocabulary
would flag essentially every issue and train its readers to ignore the gate —
the same instruction-shaped-fragment discipline `warn-operator-gated.sh` applies
to its own `PHRASES` (see [Operator-gate advisory scan](../../loom-sweep/references/sweep-scheduling-signals.md#operator-gate-advisory-scan-body-phrase--title-prefix-detection-5137-extended-6391)).

**One whole-item exemption: the `out-of-band: none` declaration (#16385, #16871).**
An item whose *entire* text is the bare `out-of-band: none` or the sentence
`out-of-band: none; all criteria are ci-checkable` **declares the absence of
out-of-band checks and is classified CI-checkable** — it does not match the
group-4 phrase `out-of-band`. Without the exemption Champion held the close on
fully CI-verified issues that merely stated they needed no live check: the
sentence form (kicad-tools #10971), and the bare form, which sent sixteen merged
klayout-tools issues to `loom:operator`. The script applies it to the item
after the task-list prefix is stripped, wrapped continuation lines are joined and
whitespace-collapsed, the text is case-folded, and `` ` `` / `*` / `_` emphasis
characters are removed; the matches themselves are the script's
`OUT_OF_BAND_NONE_BARE_RE`, `^out-of-band:[[:space:]]*none[,.;]?$`, and
`OUT_OF_BAND_NONE_RE`,
`^out-of-band:[[:space:]]*none([,.;][[:space:]]*|[[:space:]]+)all[[:space:]]+criteria[[:space:]]+are[[:space:]]+ci-checkable\.?$`.
The bare form is `out-of-band: none` with optional whitespace after the colon and
one optional trailing `,` / `.` / `;` — `Out-of-band: none`, `Out-of-band: none.`
and `**Out-of-band: none**` all match. The sentence form takes, after `none`, `,`
/ `.` / `;` (optionally followed by whitespace) or plain whitespace, keeps
`ci-checkable` hyphenated, and allows one trailing `.` —
`Out-of-band: none; all criteria are CI-checkable.`,
`Out-of-band: none, all criteria are CI-checkable`,
`Out-of-band: none. All criteria are CI-checkable` and
`**Out-of-band: none; all criteria are CI-checkable.**` all match. Both are
anchored `^…$` and whole-item **on purpose**: any additional text in the same
item (`Out-of-band: none; all criteria are CI-checkable, except as noted below`,
`Out-of-band: none (all criteria are CI-checkable)`), a qualifier on the bare
form (`Out-of-band: none yet`), a changed word (`some criteria are CI-checkable`),
a missing separator (`noneall criteria are CI-checkable`), and any other phrasing
of "none" — including the spaced siblings `out of band: none` and
`out of band: none; all criteria are CI-checkable`, which the regexes do not
match — still go through `OUT_OF_BAND_PHRASES` unchanged and hold like any other
group-4 criterion. The declaration covers only its own item: a sibling bullet
that does match (`- [ ] Confirm delivery on the next scheduled run.`) is still
reported.

**This phrasing is close-blocking, not advisory.** An issue author or Curator who
writes one of those fragments into an acceptance criterion is not adding
color — they are declaring that a merged, green PR is **not** sufficient
evidence for that line, and Champion will hold the issue open until someone
attests the step. The converse obligation is just as real: do not reach for this
vocabulary when a criterion genuinely is CI-checkable ("the suite covers the
previously-dropped shape" rather than "confirm it works on the next real run"),
or the gate becomes noise. `curator.md` → "Required Sections" carries the same
note for the curation side.

**A checked `- [x]` box is classified exactly like an unchecked one.** In the
incident the person who checked the box was the person whose assumption was
untested; a checkbox carries no author, no timestamp, and no binding to a tree.
Only the marker below satisfies this gate.

**3. The evidence marker: `<!-- loom:ac-verified sha=<head> -->`.** Modeled
directly on `judge.md`'s `<!-- loom:verdict-sha sha=... verdict=... -->` (#5686),
which answers "which tree does this verdict describe"; this one answers **"was
the out-of-band step actually performed, and against which tree"**.

- **Who posts it**: whoever performed the step — the Builder, the operator, or
  the Judge who witnessed a recorded live run (`judge-reference.md` → "Live Verification
  and the Circular-Fixture Smell", form (b)) — and it counts only from a
  **trusted author** (#9548: an outsider's marker is prose).
- **Where**: a comment on the linked issue or the PR, or the PR body when the
  PR's author is trusted. The classifier searches all three.
- **Form**: the full HTML-comment shape with a **hex** SHA of 7–40 characters,
  `<!-- loom:ac-verified sha=<40-char or abbreviated head> -->`. Anchoring to the
  complete comment form is what stops prose that merely quotes the syntax with a
  `<head>` placeholder from reading as a live marker (the #4840 anchoring rule
  `extract-capability-markers.sh` also follows).
- **What it must accompany**: prose saying what was run and what was observed —
  the same requirement a verdict comment carries. The marker is the machine-
  readable half, not the whole claim. **Do not stamp it for a step you did not
  perform**; that converts this gate back into the silent close it exists to
  prevent, with a paper trail that says otherwise.
- **SHA binding**: the marker satisfies the gate only when its SHA is the PR's
  merged `headRefOid` (abbreviation-tolerant in either direction). A marker
  naming a different tree is `STALE-MARKER` (exit `13`) and holds exactly like no
  marker at all — evidence about another tree is not evidence about this one,
  the same fail-safe the verdict-SHA convention applies.

**4. Hold behavior when a criterion is unverified.** On exit `12` or `13` —
and only on those two — the issue must **not** be left closed. The PR stays
merged — this gate is about the issue's state, never about reversing a merge.
Since #14905 the **daemon** performs the hold (`hold_for_unverified_ac` in
`merge_observation.rs`); Champion does not. The hold is, in order (#17154):

1. post one notice per `(PR, head SHA)` hold episode, idempotent on the marker
   `<!-- champion:ac-hold pr=<N> sha=<head> -->`. It names the unmet criteria
   verbatim and shows the `loom:ac-verified` marker **shape** with a `<head>`
   placeholder — never a live `sha=<head>` literal, which the classifier would
   read as evidence and self-satisfy the hold it just posted (#13900). The
   notice comes **first and gates the rest**: a hold whose reason is not on the
   issue is a silent `loom:operator` label that neither the operator nor any
   role can act on;
2. reopen the issue if GitHub's own `Closes #N` linkage already closed it —
   the load-bearing half, since by the time anything runs the silent close has
   usually already happened;
3. add `loom:operator` (the engine has stopped until a human performs or attests
   one step). Idempotent.

**No notice, no hold.** If the notice cannot be posted, nothing is reopened or
labeled: the issue stays exactly as found, the close check is left unmarked, and
a later pass retries (#17154 — the order used to be reopen → notice → label, and
240 of the 336 issues one host held carried no notice at all).

**To clear a hold**: perform the step, comment what you ran and observed, end
with `<!-- loom:ac-verified sha=<head> -->` (full 40-char SHA or a 7+-char
abbreviation of the merged head), and close the issue. If the criterion was never
actually out-of-band, reword it so it no longer reads as live/scheduled/over-time.

**5. Exit `1` (ERROR) is no verdict — leave the issue as found and retry.**
A missing classifier script, one that could not spawn, or a usage /
precondition failure is a **host fault, not evidence about the issue**, so the
daemon neither holds nor closes on it: the issue stays exactly as found (not
reopened, not labeled, not closed), a WARNING naming the issue and PR is
recorded, and the close check is left unmarked so a later tick retries it,
bounded by the record TTL like any other unestablished fact (`close_check` in
`merge_observation.rs`, #17154). Never group `1` with `12`/`13`: those are
verdicts that an out-of-band criterion is unmet, and only a verdict earns a
hold — which reopens the issue and routes it to the operator. Until #17154 the
daemon did group them, and one host reopened 336 closed, merged issues and
held every one for the operator, 240 with no notice at all (the likely
path: its classifier could not run). The cost of the new direction is
accepted: while the classifier is broken no hold is applied, and one broken
past the record TTL leaves an unverified issue closed — the pre-#6883
outcome for that one issue, recoverable by hand, against a fleet of silent
holds for the old direction.

**Withholding is not holding.** The `ci-green` criterion fails closed on an
ambiguous CI read (#6211) by *refusing to merge*; this gate's hold is an
*action on the issue*, and the safe direction for `1` is the one that acts on
nothing. The dependent-unblock gate in Step 4's script above still withholds
on `1`, and should: it only declines to unblock dependents and never reopens
or labels anything, so being conservative there costs a delayed unblock and
nothing more. Leave that `case` as it is, and do not copy it into the hold.

**6. What this gate does NOT catch — a clear result is not an all-clear.** The
signal is a fixed phrase vocabulary over an AC checklist, so it cannot see: an
out-of-band requirement stated only in the issue's **prose** rather than as a
checklist item; one phrased in vocabulary nobody anticipated ("watch it for a
fortnight"); or a criterion that is CI-checkable **as written** but whose test
fabricates the external payload it asserts on — that last one is Judge's
"circular fixture" smell (`judge-reference.md` → "Live Verification and the
Circular-Fixture Smell"), and the two
mechanisms are complements, not substitutes. Do not extend the vocabulary to
chase semantic cases (cf. `sweep.md` → "What this scan does NOT catch"): a
broader list would still miss the next phrasing while flagging ordinary prose.
