# Branch audit — lookup by commit (step 5b, arm 4b)

## When arm 4 misses

Arm 4 keys on the **branch's own
name** as the PR head, which misses a review/scratch branch that tracks
*someone else's* PR head — the motivating case is a local `pr-<N>-review`-style
branch checked out to review PR #N, where PR #N was itself opened from a
differently-named branch (e.g. `fix/...`). Once that PR squash-merges, the
review branch matches none of arms 1–4: `<default>` has moved on so the trees
differ, `git cherry` reports `+` (a squash never patch-id matches), and no PR
was ever opened from the review branch's own head name — yet the work is fully
landed.

## The lookup

`GET repos/{owner}/{repo}/commits/{commit_sha}/pulls` answers this directly: it
lists every PR containing a given commit, **regardless of what head it was
opened from**. The call is asked about `<branch-sha>`, the tip resolved at the
start of step 5, so a tag sharing the branch's name is never what it sees. The
block prints one line — the count line, or nothing when the lookup could not
answer:

```bash
(
  tip="<branch-sha>"
  diagnostic=$(mktemp) || exit 1
  trap 'rm -f "$diagnostic"' EXIT
  if answer=$(gh api "repos/{owner}/{repo}/commits/${tip}/pulls" \
    --jq '
      def valid_timestamp:
        if type != "string" then false
        else . as $ts | (try (fromdateiso8601 | todateiso8601) catch null) == $ts
        end;
      def valid_pr:
        if type != "object" then false
        elif (has("merged_at") | not) then false
        elif .merged_at == null then true
        else
          (.merged_at | valid_timestamp) and
          (.number | type == "number" and . > 0 and floor == .) and
          (.head | type == "object" and
            (.ref | type == "string" and length > 0 and
              (test("[[:space:][:cntrl:]]") | not)))
        end;
      if type != "array" then error("Expected a commit-pulls array")
      elif all(.[]; valid_pr) then
        map(select(.merged_at != null)) |
        "\(length) \(.[0].number // "") \(.[0].head.ref // "") \((.[0].merged_at // "")[0:10])"
      else error("Invalid PR in commit-pulls response")
      end' \
    2>"$diagnostic"); then
    cat "$diagnostic" >&2
  elif grep -qF "No commit found for SHA: ${tip} (HTTP 422)" "$diagnostic"; then
    answer="0   "    # never pushed: the forge has no such commit, zero matches
  else
    if [ -n "$answer" ]; then
      printf '%s\n' "$answer" >&2
    fi
    cat "$diagnostic" >&2
    exit 1
  fi
  positive_result='^[1-9][0-9]* [1-9][0-9]* [^[:space:]]+ [0-9]{4}-[0-9]{2}-[0-9]{2}$'
  if [[ "$answer" != "0   " && ! "$answer" =~ $positive_result ]]; then
    printf '%s\n' 'Unparseable commit-pulls lookup result' >&2
    exit 1
  fi
  printf '%s\n' "$answer"
)
```

The jq program validates the raw array before filtering or formatting it.
Each entry must be an object with an explicit `merged_at` field. A null merge
time is an unmerged PR. For every merged PR, require a UTC timestamp in
`YYYY-MM-DDTHH:MM:SSZ` form that round-trips through the date parser, a positive
integer PR number, and a nonempty string head ref without whitespace or control
characters. A missing field or invalid value anywhere in the array fails the
lookup. Only then filter the merged PRs and shorten the date for the report.

The block also validates the entire count line before reading its fields:
accept the zero-match line or a complete positive result with the count, PR
number, head ref and date. Shell word splitting can shift fields when metadata
is missing. Incomplete or malformed output goes to 5c.

A validated positive result means the branch's tip commit is contained in a
merged PR and can be safely deleted. The report names the PR number, the head
branch it was actually opened from (`.head.ref`), and the merge date. The
`via <head-ref>` field identifies containment through the commit lookup:
`landed (squash), merged PR #N via <head-ref> (<date>)`.

A branch arm 4 turned away for its head is settled here too. A tip *behind* the
head its PR merged at is one of that PR's commits, so it clears, and
`<head-ref>` is then the branch's own name. A tip carrying a commit added
*after* the merge clears only if the forge finds that commit in a merged PR.

**A tip the forge has never received is a count of 0, not a failed lookup.**
When the commit was never pushed the forge has no such object, and the call
exits non-zero with `gh: No commit found for SHA: <tip> (HTTP 422)`. That is a
definite answer — no merged PR contains this commit — so the block turns it
into the same zero line a commit in no merged PR produces. It is recognised by
**both** halves of that line, the `422` status and the diagnostic naming the
very `$tip` the call asked about, so nothing else slips in under it. The branch
is kept, and ends at the `unique work: N commits found nowhere else` below
like any other branch no arm could place: the work exists nowhere else, and
here the forge has said so. `unverifiable` is for a lookup that could not
answer; this one did.

On a successful lookup stdout carries only the count line, even if `gh` writes
diagnostics such as a `GH_DEBUG=api` trace to stderr. Those diagnostics stay on
stderr. The missing-commit match inspects the captured diagnostic only after a
non-zero exit.

Every other non-zero exit is still a failure, and the block prints no line and
leaves the reason on stderr: a 422 that names some other SHA or says something
else, a 404, rate limiting, no network, `gh` missing or unauthenticated.
