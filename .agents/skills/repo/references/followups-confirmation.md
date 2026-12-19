# `/repo:followups` Reference — Confirmation templates (step 4)

Moved verbatim from `commands/repo/followups.md` (step 4). Read this before presenting the table. The approval gate itself, the `--dry-run` stop and the rule that a held row is never filed by a plain "yes" stay inline in the command.

**If step 3c found `source-looks-confidential = true`, print a distinct,
louder warning immediately above the table whenever at least one row's `Vis`
is `public` or `unknown`** — `unknown` is already treated as public per 3b's
fail-closed rule, so the warning follows that same treatment rather than
requiring a literal `public` cell. This is additive to the `Vis` column, not
a replacement for it, since `Vis` alone reports the target's visibility and
says nothing about whether the *source* considers itself off-limits:

```
⚠️  SOURCE REPO LOOKS CONFIDENTIAL — filing to a PUBLIC repo below. This
    repo's CLAUDE.md carries a confidentiality/pre-disclosure signal (step
    3c); the body of any row marked `public` will be publicly visible once
    filed. Advisory only — review before approving, filing is not blocked.

FOLLOW-UPS FROM THIS SESSION
============================
| # | Target repo        | Vis     | Title                              | Dedup                    |
|---|--------------------|---------|------------------------------------|--------------------------|
| 1 | 2AMLogic/repo      | public  | orphans check misses nested dirs   | NEW                      |
| 2 | 2AMLogic/loom      | public  | worktree.sh fails on detached HEAD | near #217 (issue)        |
| 3 | 2AMLogic/repo      | public  | followups dedup also matches PRs   | in flight: #99 (PR)      |
| 4 | 2AMLogic/anvil     | public  | (docs gap) …                       | NEW                      |
| 5 | UNKNOWN            | unknown | kicad-tools DRC false positive     | ask — no slug            |
```

When 3c found no confidentiality signal, or every row's `Vis` is `private`
(the one case that is not treated as public), show the table alone with no
preamble warning — the ordinary confirm is sufficient.

**If step 3c set `source-block-mode = true` (the `.repo/scrub.toml`
`source_confidential = "block"` opt-in), replace the warning above with a
hold instead** — this is a different posture from the advisory warning, not a
louder version of it. Every row whose `Vis` is `public` or `unknown` is marked
`HOLD — source firewall` in the table by default, the same convention step 3b
already uses for `HOLD — needs redaction`, and that row is **not** filed by
the ordinary "approve the set" confirmation below — filing it requires the
operator to give a separate, explicit per-run override naming the held row(s)
after being told the hold exists, not a bare "yes" to the table as a whole:

```
🔒 SOURCE FIREWALL ACTIVE — this repo's .repo/scrub.toml sets
    source_confidential = "block". Every row below marked HOLD — source
    firewall is held by default; approving the set below does NOT file
    it. To file a held row anyway, say so explicitly for that row number
    after this warning — a plain "yes" to the table is not an override.

FOLLOW-UPS FROM THIS SESSION
============================
| # | Target repo        | Vis     | Title                              | Dedup                   | Hold                    |
|---|--------------------|---------|------------------------------------|--------------------------|-------------------------|
| 1 | 2AMLogic/repo      | public  | orphans check misses nested dirs   | NEW                     | HOLD — source firewall  |
| 2 | 2AMLogic/repo      | private | internal note about this repo      | NEW                     | —                       |
```

A row targeting this repo, or any row whose `Vis` is `private`, is never held
by block mode — only `public`/`unknown` rows are, the same fail-closed set the
advisory warning above already targets. `--dry-run` still stops before any
filing, block mode included, and does not by itself count as reviewing (let
alone overriding) a hold.

Like the rest of this command's confirmation gate, the step 3c warning is
**purely advisory** in the default case (no `.repo/scrub.toml`
`source_confidential` key) and in the boolean `source_confidential = true`
case — it never blocks filing and never auto-redacts a body; it exists only to
put the source/target mismatch in front of the user at the moment they decide,
the same "confirm, never auto-apply" posture the rest of the command already
holds. Block mode (`source_confidential = "block"`), described just above, is
the one deliberate exception: it is opt-in, structured, and never triggered by
the CLAUDE.md keyword scan on its own.
