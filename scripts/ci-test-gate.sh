#!/usr/bin/env bash
# The pass/fail rule behind ci.yml's `Tests (gate)` job (issue #9367).
#
# `Tests (gate)` is the one check the `main` ruleset requires for the test
# suite, so the `test` matrix can change shape (#9369, #11405) without leaving
# PRs pending on a check name that no longer exists. The job
# `needs: [main-coverage, test, test-coverage]` and runs with `if: always()`;
# this script turns those jobs' results into its verdict.
#
# Inputs (environment, wired in ci.yml):
#   MAIN_COVERAGE_RESULT   needs.main-coverage.result
#   COVERED                needs.main-coverage.outputs.covered
#                          ('' when the probe job never answered)
#   TEST_RESULT            needs.test.result -- a matrix job's aggregate, so
#                          `success` means EVERY version and shard succeeded
#   COVERAGE_RESULT        needs.test-coverage.result -- the job that combines
#                          the 3.12 shards' coverage and applies the floors
#   EVENT_NAME             github.event_name
#
# Pass -- an allow-list; nothing else passes:
#   1. TEST_RESULT and COVERAGE_RESULT are both success.
#   2. EVENT_NAME is pull_request, TEST_RESULT is success and COVERAGE_RESULT
#      is skipped: a PR run collects no coverage (#8489).
#   3. MAIN_COVERAGE_RESULT is success, COVERED is true, and TEST_RESULT and
#      COVERAGE_RESULT are both skipped: a push whose commit already passed its
#      merge group skips the suite by design (#8483), vouched for by a probe
#      that itself succeeded.
# Fail (exit 1): every other combination -- a failed, cancelled or uncovered-
#      skipped job, and a `covered=true` from a probe job that did not
#      succeed. CI principles rules 6 and 7: a check that did not run must not
#      read as a check that passed.
# A red probe does not by itself fail the gate when the suite ran and passed:
#      `test` runs on a red probe (its `if:` is `!cancelled()`), so that commit
#      is verified, and the probe's own red job is what surfaces the probe.
#
# Exit: 0 pass, 1 gate failed, 2 input missing. Stdlib bash only.
set -eu

[ "$#" -eq 0 ] || {
  echo "usage: $0   (inputs come from the environment; see the header)" >&2
  exit 2
}

for input in MAIN_COVERAGE_RESULT TEST_RESULT COVERAGE_RESULT EVENT_NAME; do
  if [ -z "${!input:-}" ]; then
    echo "::error::Tests (gate): ${input} is unset, so the verdict cannot be read. Failing closed."
    exit 2
  fi
done

probe="$MAIN_COVERAGE_RESULT"
covered="${COVERED:-}"
suite="$TEST_RESULT"
floors="$COVERAGE_RESULT"
state="event=${EVENT_NAME}, probe=${probe}, covered='${covered}', test='${suite}', coverage='${floors}'"

if [ "$suite" = success ] && [ "$floors" = success ]; then
  echo "Tests (gate): ok -- every Tests (Python) leg and the coverage job succeeded (${state})."
  exit 0
fi

if [ "$EVENT_NAME" = pull_request ] && [ "$suite" = success ] && [ "$floors" = skipped ]; then
  echo "Tests (gate): ok -- every Tests (Python) leg succeeded; a PR run collects no coverage (${state})."
  exit 0
fi

if [ "$probe" = success ] && [ "$covered" = true ] && [ "$suite" = skipped ] && [ "$floors" = skipped ]; then
  echo "::notice::Tests (gate): the Tests (Python) legs were skipped because this commit already passed its merge group (#8483); the Merge-group coverage probe job names the covering run."
  exit 0
fi

echo "::error::Tests (gate): FAILED -- this run did not verify the tree (${state}). Required: every Tests (Python) leg and Tests (coverage) succeeded (a PR run has no coverage job), or a successful probe reported covered=true and they were skipped. Re-run in place with: gh run rerun --failed <run-id> (do not cancel the run)."
exit 1
