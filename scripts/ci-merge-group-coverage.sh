#!/usr/bin/env bash
# Did this commit already pass the merge queue for this workflow? (#8483)
#
# Writes `covered=true|false` to $GITHUB_OUTPUT. The merge queue lands the
# exact commit it tested, so a push to main whose SHA has a `completed` and
# `successful` merge_group run of the same workflow file repeats a suite that
# already passed; ci.yml's heavy jobs skip on that answer, and tt-corpus-sample
# likewise.
#
# Fail-closed: the ONLY path to covered=true is one such run. Any other event,
# an API error, an unreadable payload, and zero or only failed / cancelled /
# in-progress runs all give covered=false, so the full suite runs unchanged.
# A skipped push is never silent: the covering run is named in a ::notice::.
set -eu

usage() {
  echo "usage: $0 <workflow-file>   (a bare file name under .github/workflows/)" >&2
  exit 2
}

[ "$#" -eq 1 ] || usage
workflow="$1"
case "$workflow" in
  ''|.*|*[!A-Za-z0-9._-]*) usage ;;
esac

# `covered` is a verdict the workflow acts on; the one thing that must never
# happen is an output file without it, which the `if:` would read as covered.
: "${GITHUB_OUTPUT:?GITHUB_OUTPUT must name the output file of this step}"
emit() {
  printf 'covered=%s\n' "$1" >>"$GITHUB_OUTPUT"
}

if [ "${GITHUB_EVENT_NAME:-}" != "push" ]; then
  echo "event is '${GITHUB_EVENT_NAME:-unset}', not push: nothing can cover this run."
  emit false
  exit 0
fi

fail_closed() {
  echo "::warning::$1 The full suite runs."
  emit false
  exit 0
}

if [ -z "${GITHUB_REPOSITORY:-}" ] || [ -z "${GITHUB_SHA:-}" ]; then
  fail_closed "GITHUB_REPOSITORY or GITHUB_SHA is unset; the merge-group coverage probe cannot run."
fi

# Server-side filters narrow the listing. Check each result for a successful,
# completed merge-group run on the requested commit before skipping this push.
query="repos/${GITHUB_REPOSITORY}/actions/workflows/${workflow}/runs"
query="${query}?event=merge_group&status=success&head_sha=${GITHUB_SHA}&per_page=5"

stderr="$(mktemp)"
trap 'rm -f "$stderr"' EXIT

if ! payload="$(gh api "$query" 2>"$stderr")"; then
  echo "gh api failed for ${query}:" >&2
  cat "$stderr" >&2
  fail_closed "The merge-group coverage probe could not read the forge."
fi

if ! covering="$(python3 -c '
import json, os, sys

try:
    runs = json.load(sys.stdin)["workflow_runs"]
except (ValueError, KeyError, TypeError):
    sys.exit(1)
if not isinstance(runs, list):
    sys.exit(1)
for run in runs:
    if not isinstance(run, dict):
        continue
    if run.get("event") != "merge_group":
        continue
    if run.get("head_sha") != os.environ["GITHUB_SHA"]:
        continue
    if run.get("status") == "completed" and run.get("conclusion") == "success":
        run_id, url = run.get("id"), run.get("html_url")
        if isinstance(run_id, int) and isinstance(url, str) and url:
            print(run_id, url)
        break
' <<<"$payload")"; then
  fail_closed "The merge-group coverage probe could not read the answer from the forge."
fi

if [ -z "${covering:-}" ]; then
  echo "::notice::No successful merge_group run of ${workflow} for ${GITHUB_SHA}: the full suite runs on this push."
  emit false
  exit 0
fi

echo "::notice::${workflow} merge_group run ${covering} already verified ${GITHUB_SHA}; the heavy jobs of this push are skipped (#8483)."
emit true
