# `/repo:optimize-ci` Reference — Fan-out survey (`--all-repos`)

Moved verbatim from `commands/repo/optimize-ci.md` (`## Fan-out survey`). Read this before running the survey. That the survey never writes stays inline in the command.

Enumerate exactly as [[deps]]' fan-out survey does — explicit `--owner`, else
the origin's owner; `--paginate`; org endpoint first, user endpoint on 404;
archived repos excluded and counted in the header:

```bash
gh api orgs/OWNER/repos --paginate --jq '.[] | select(.archived == false) | .full_name'
gh api users/OWNER/repos --paginate --jq '.[] | select(.archived == false) | .full_name'
```

Then, per repo, read its workflows via the contents API — no clone:

```bash
python3 .claude/skills/repo/scripts/repo-optimize-ci.py report --repo OWNER/NAME --remote --json
```

A repo with no workflows reports `workflowsFound: 0` (a `no CI` row, not an
error). The helper reports that only for a confirmed absence: the workflow
directory answers 404 while the root listing at the same ref is readable, or
GitHub answers that the repository is empty. A workflow directory, a listed
workflow file or a root listing it cannot read makes it exit non-zero with
`repo-optimize-ci: could not check OWNER/NAME: <endpoint>: <error>` on stderr
and nothing on stdout, so an unknown repo, a private repo the token cannot see,
a ref that does not exist and one unreadable workflow file are never a `no CI`
row or a report on fewer workflows. A helper exit that is non-zero or a listed
repo whose contents cannot be read is a **could not check** row naming the
failure — never a silently dropped row or a guessed state.

```
CI OPTIMIZATION SURVEY — OWNER (14 repos, 1 archived excluded)
===============================================================
| Repo          | Est. wasted min (30d) | Critical | Top finding                          |
|---------------|-----------------------|----------|--------------------------------------|
| OWNER/alpha   | ~512                  | 0        | e2e.yml unfiltered-pr-workflow       |
| OWNER/beta    | ~140                  | 1        | ci.yml required-check-workflow-paths |
| OWNER/gamma   | not measured          | 0        | build.yml cache-key-never-hits       |
| OWNER/delta   | —                     | —        | no CI                                |
| OWNER/epsilon | —                     | —        | could not check (403 reading contents) |
```

Rank by each repo's `summary.estMinutesSavedTotal`, not by summing
`estMinutesSaved` yourself: it counts one default-branch figure per workflow and
never adds the exclusive hourly / three-hour batching alternatives. A
`heavy-default-branch-suite` is a decision to surface, not to apply. Repos with any `critical` finding are
flagged regardless of minutes, because a blocked-forever PR costs more than any
runner time.
