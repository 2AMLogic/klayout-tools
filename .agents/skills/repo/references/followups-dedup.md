# `/repo:followups` Reference — Dedup details (step 3)

Moved verbatim from `commands/repo/followups.md` (step 3). Read this before running that step.

## Match type and scope of the search

**A dedup query MUST carry the match type, not only the URL.** The
`[\(if .pull_request then "PR" else "issue" end)]` expression above is
load-bearing, not decoration: it is the only field that classifies each row
*as output*, without the reader having to notice `/pull/` inside a URL. If you
write your own `--jq` instead of using this one, it **must** emit the type as
well as `html_url` — a query that prints only `#number title` is not a valid
dedup query for this step, however convenient its output looks. This rule is
not hypothetical: a live run hand-rolled a `#number title` query, lost the
type, reported an open PR as a duplicate issue, and closed it (repo#515).

**Pull requests are deliberately in scope.** `search/issues` returns both
issues **and pull requests** — the `issues` in the route name is GitHub's
issue-tracker sense of the word, and the step title uses it the same loose way.
This is intentional and is *not* narrowed with `+is:issue`: an open PR covering
a candidate is a **stronger** dedup signal than an open issue, because it means
the work is already in flight rather than merely proposed. Filtering PRs out
would discard exactly the signal that matters most for "don't re-file something
already being worked on". The cost of the wider result set is absorbed by
safety rule 2 — near-matches are always flagged to the user, never
auto-skipped or auto-filed-over — and by the type expression above, which
states which kind each match is instead of leaving it to be inferred from
`html_url`.

Search result items already carry `number`, `title`, and `html_url` — plus a
`pull_request` object that is present only on pull requests, which is what the
type expression tests — so this is a straight replacement for the old
`--json number,title,url` output shape with no second-pass mapping needed.
That parity covers the output **shape** only, not the result **set**: the old
`gh issue list --search` form returned issues only, while this one is
deliberately broader (see above).

## Why REST search, not `gh issue list --search`

**Why not `gh issue list --search`:** it goes through GitHub's GraphQL API,
whose rate-limit bucket is separate from REST's and is routinely exhausted on a
busy multi-agent host while the `core` budget sits nearly unused. `search/*` is
a third bucket again (30 requests/minute authenticated), so deduping here costs
nothing from the pool step 5 needs to actually file. Check live budgets with
`gh api rate_limit --jq .resources` if either step starts failing.

## Verifying the type, and implementations

**Verify the type before you write a number into a row.** The search output's
type expression is the primary signal; when a number reaches this step from
anywhere else (an earlier turn, the operator, a hand-rolled query), re-derive
it from the forge before classifying:

```bash
gh api "repos/<slug>/issues/<n>" --jq '.pull_request != null'   # true => it is a PR
```

`gh issue view <n>` is **not** a type check: it accepts a PR number and none
of `title`/`state`/`createdAt` reveals which kind it is. Neither is
`gh issue close` / `gh issue comment` — both act on a PR number without
warning, and `gh issue close` prints `✓ Closed issue …` for a closed *pull
request* (repo#515).

**An implementation is not a duplicate.** If one item lists the other in its
`closingIssuesReferences`, the PR *implements* that issue — that is the
strongest possible "already in flight" signal and the weakest possible case
for treating either as redundant. Report it as `in flight`, never as a
duplicate of the thing it implements.
