---
name: "followups"
description: "Capture follow-on work surfaced during this session and file it as issues — routed to this repo or the right upstream tool repo, always confirmed first"
domain: repo
type: command
user-invocable: true
---

# /repo:followups — File Session Follow-Ups

Mine the current working session for follow-on work that was surfaced but not
done — bugs found-but-not-fixed, deferred TODOs, documentation gaps, and
limitations discovered in an upstream tool while using it — then file each as an
issue in the right repo (this repo, or an upstream tool repo like Loom / Anvil /
Repo Skills / kicad-tools).

Unlike every other `/repo:*` command, which scans repo / git / filesystem
state, this one mines the **conversation**: the deferred work and discovered
bugs that only exist in the session's context. Filing is outward-facing — for
upstream targets it writes into *other people's* repos, usually public ones —
so this command is in the same "always confirm first" class as `release`
and `update-tools`, never the auto-apply behavior of the hygiene
commands. **Confirmation is the default and only mode; there is no `--ask` flag
because there is nothing to opt into.**

Mining a private session and publishing into a public repo is a visibility
boundary crossing, so every cross-repo candidate is scrubbed at authoring time
against [[scrub]]'s detection classes before it is ever proposed — see step 3b.

## Usage

```
/repo:followups                 # Review this session, propose issues, confirm, then file
/repo:followups --dry-run       # Propose only — show what would be filed, file nothing
/repo:followups --repo loom     # Restrict to follow-ups targeting one tool repo
/repo:followups --here          # Only this repo; skip all upstream tool repos
```

## Steps

### 1. Mine the session for candidates

Review the working session and collect concrete follow-on work in four
categories. Only include work that was actually surfaced — do not invent tasks.

- **Bugs found but not fixed** — something broke or misbehaved and was noted
  but left unaddressed (in this repo's code or in a tool being used).
- **Deferred TODOs** — "we should do X later", "out of scope for now",
  intentionally punted work.
- **Documentation gaps** — missing/stale/wrong docs noticed while working.
- **Upstream tool limitations** — a bug, missing feature, or rough edge in an
  installed tool (Loom, Anvil, Repo Skills, squad, kicad-tools) hit while using it.

For each candidate capture: a one-line title, the context / where it came up in
the session (repro if it's a bug), and suggested acceptance criteria.

### 2. Build the target-routing table

Every candidate has to land in *some* repo. Build the routing table by reusing
`/repo:update-tools`' discovery — do **not** hardcode a repo list.

- **This repo** (`origin`): follow-ups about the Repo Skills commands
  themselves, or whatever code/docs live in the current repo. Derive its slug
  with `git config --get remote.origin.url`.
- **Upstream tool repos**: discover installed tools exactly as
  `/repo:update-tools` step 1 does — sweep for `install-metadata.json`, resolve
  each tool's local source clone **sidecar-first** in the order that is
  normative in the [tool-package installer contract][contract] (requirement
  **C6**), and derive the GitHub slug from that clone's `origin` remote.
  When Loom's local lookup yields no clone, use the canonical GitHub slug
  verified from `loom_source_remote` in `/repo:update-tools` step 1.
  Repo Skills' own root resolves by a self-target short-circuit and is never UNKNOWN.
  Route each tool once: `.agents/skills/<tool>/install-metadata.json` is a
  sidecar-free mirror of the `.claude/` receipt, never a second tool.

  [contract]: https://github.com/2AMLogic/repo/blob/main/INSTALLER-CONTRACT.md
- **Unresolvable targets** are marked **UNKNOWN** and surfaced for the user to
  name a slug, per the safety rules; a candidate that doesn't clearly belong to
  any discovered repo is surfaced for a target decision — never dropped, never
  guessed.

**Read before running this step:** `.claude/skills/repo/references/followups-routing.md` (or `.agents/skills/repo/references/followups-routing.md`) — the discovery commands, the
self-target short-circuit, the per-tool exceptions (kicad-tools, squad, Loom)
and the C6 signature check.

Honor scope flags: `--here` keeps only this-repo targets; `--repo <tool>`
restricts to a single discovered tool.

### 3. Dedup against existing open issues

Before proposing to file, check each target repo for issues that already cover
the candidate so nothing is re-filed. Query the **REST search** endpoint, not
`gh issue list --search`:

```bash
gh api "search/issues?q=repo:<slug>+state:open+<key+terms>&per_page=30" \
  --jq '.items[] | "#\(.number) [\(if .pull_request then "PR" else "issue" end)] \(.title) \(.html_url)"'
```

**A dedup query MUST carry the match type** (`PR` or `issue`), not only the
URL — the `--jq` above does; a hand-rolled query that prints only `#number
title` is not a valid dedup query for this step (repo#515). Pull requests are
deliberately in scope: an open PR covering a candidate is a stronger dedup
signal than an open issue. Never narrow the search with `+is:issue`.

**Read before running this step:** `.claude/skills/repo/references/followups-dedup.md` (or `.agents/skills/repo/references/followups-dedup.md`) — why PRs are in scope, why REST search
rather than `gh issue list --search`, the forge type check, and why an
implementing PR is never a duplicate.

Terms go into `q` as `+`-joined tokens; URL-encode anything that isn't
alphanumeric, and quote the whole URL so the shell leaves it alone.

Classify each candidate against its target repo's open issues **and pull
requests** (the search returns both, per the note above). **Every
classification names the match type** — there is no type-less near-match:

- **New** — no match; propose to file. Reported as `NEW`.
- **Near-match on an issue** — a similar *issue* exists; **flag it for the
  user** with the existing issue's number and URL and let them choose: file
  anyway, skip, or comment on the existing one. Reported as
  `near #N (issue)`. Never silently file over it or silently drop it.
- **Near-match on a pull request** — the match is a PR, so the work is already
  **in flight**. Reported as `in flight: #N (PR)` — never as a "duplicate",
  and never with the word *duplicate* attached to a PR number at all. A PR
  match argues *more* strongly for skip-or-comment than an issue match does.
  Commenting works either way (`POST /issues/<n>/comments` accepts a PR
  number), but on a PR the comment lands in that PR's conversation rather than
  on a standalone issue, so confirm that's what the user wants.

**Verify the type before you write a number into a row** whenever it reaches
this step from anywhere but the search output above:

```bash
gh api "repos/<slug>/issues/<n>" --jq '.pull_request != null'   # true => it is a PR
```

`gh issue view <n>` is **not** a type check. A PR that implements an issue is
`in flight`, never a duplicate of it.

### 3b. Scrub cross-repo candidates before they are proposed

Candidates are mined from a **private working session**; every target that is
not this repo is someone else's repo, usually a **public** one. Filing is the
point of no return — an issue body is only `removable-by-deletion` and a PR
comment is `permanent` (per [[scrub]]) — so the scrub happens here, at authoring
time, before the set is proposed in step 4.

**Scope: every candidate whose target repo is not this repo.** That is each
upstream target from step 2, plus any UNKNOWN once the user names a slug for
it. `--here` keeps only this-repo targets and therefore **skips this step
entirely** — filing into the repo the session is already working in crosses no
boundary. A `--repo <tool>` run is still cross-repo and is in scope.

Resolve each distinct target's visibility once, and carry it into step 4's
`Vis` column:

```bash
gh repo view <slug> --json visibility --jq '.visibility | ascii_downcase'
```

Read every candidate's title and body against [[scrub]]'s **Detection classes**
table (do not restate it here) plus three session-specific classes — consumer
identity, environment fingerprint, session identifiers — and **rewrite** a
finding before the draft is shown. The bar follows the target's visibility:
**public** is the full bar, **private** a lower one, and **unknown** is treated
as **public** (fail closed). A candidate that cannot be written without a
sensitive value is **not quietly dropped and not filed as drafted** — carry it
into step 4 marked `HOLD — needs redaction` and let the user decide.

**Read before running this step:** `.claude/skills/repo/references/followups-scrub.md` (or `.agents/skills/repo/references/followups-scrub.md`) — the session-specific class table, the
bar by visibility, the preferred cite-don't-quote style, and the rationale.

### 3c. Detect source-repo confidentiality

3b resolves how public each *target* is; this step checks the *source* — whether
this repo's own root `CLAUDE.md`, `AGENTS.md` or `GEMINI.md` (or
`.repo/scrub.toml`) declares it confidential or pre-disclosure. It runs
**once per session** and produces two repo-wide flags for step 4:
`source-looks-confidential` (warn-only; set by a confidential phrase in any of
those instruction files or `source_confidential = true`) and `source-block-mode`
(set **only** by `source_confidential = "block"` in `.repo/scrub.toml`, never by
the keyword scan). When in doubt, warn; only when all three instruction files
are missing does the scan set nothing.

**Read before running this step:** `.claude/skills/repo/references/followups-source-confidentiality.md` (or `.agents/skills/repo/references/followups-source-confidentiality.md`) — the phrase list, the `.repo/scrub.toml`
opt-ins and why the keyword scan never sets block mode.

### 4. Report the proposed set and confirm

Present the full proposal and get explicit approval before touching any repo.

**Source-repo gate (from step 3c).** If `source-looks-confidential` is set,
print a distinct, louder `⚠️  SOURCE REPO LOOKS CONFIDENTIAL` warning immediately
above the table whenever at least one row's `Vis` is `public` or `unknown` —
advisory only: filing is not blocked. If `source-block-mode` is set, replace it
with a `🔒 SOURCE FIREWALL ACTIVE` hold instead: every `public`/`unknown` row is
marked `HOLD — source firewall` and is **not** filed by approving the set — a
plain "yes" to the table is not an override; filing a held row needs a separate,
explicit per-run override naming that row. A row targeting this repo, or whose
`Vis` is `private`, is never held. `--dry-run` still stops before any filing,
block mode included. With no signal, or every row `private`, show the table
alone.

**Read before presenting the table:** `.claude/skills/repo/references/followups-confirmation.md` (or `.agents/skills/repo/references/followups-confirmation.md`) — the exact warning and hold
templates, the example tables (the `Vis` and `Dedup` columns, with the Hold
column in block mode) and the advisory-vs-block rationale.

For each proposed issue show the target repo, its visibility, title, a body
preview (context / repro / suggested acceptance criteria), and dedup status.
Then confirm which to file. **If `--dry-run` was passed, stop here — file
nothing.**

The `Vis` column is step 3b's resolved visibility — `public`, `private`, or
`unknown` — and it is what tells the user (and anyone reading the transcript
later) which scrub bar each row was held to. Show the **scrubbed** body in the
preview, note which rows were rewritten, and mark any `HOLD — needs redaction`
row so an unscrubbable candidate is decided on rather than skimmed past. A row
targeting this repo still shows its visibility but carries no scrub obligation
(step 3b skips it) — say so rather than leaving the cell blank.

The `Dedup` column carries step 3's classification: `NEW`, a match, or `ask`
for an unresolved target. **A match cell always states the type** — step 3
searches open issues *and* open pull requests on purpose, so the cell is
`near #N (issue)` or `in flight: #N (PR)` (rows 2 and 3 of the example table in
the confirmation guide), never a bare
`near #N` and never the word "duplicate" against a PR number. A PR match means
the work is already in flight, which usually changes the user's choice; a
type-less cell is what let a live run propose closing an approved PR as a
duplicate issue (repo#515).

**This table proposes filings, not actions on existing items.** A match row
records what exists and hands the decision to the user; it is never a
"close #N" / "relabel #N" instruction, and approving the table never authorizes
one. See safety rule 9.

### 5. File the approved issues

For each approved, non-UNKNOWN candidate, write the body to a scratch file and
POST it through REST. **Use a literal, spelled-out scratch path — never a
shell variable — as the `>` redirect target and the `--input` argument.** In a
Loom-managed repo the destructive-write guard denies a write whose target is
an unexpanded shell variable outright, because it cannot statically resolve
where the write lands and a variable-rooted path might resolve inside a repo
with live worktrees (#4921/#4178); a literal path sidesteps that ambiguity
entirely, so do not "clean this back up" into `$BODY` / `$PAYLOAD` variables
for readability. Prefer the session's own scratchpad directory when the
agent has one (it is both literal and guaranteed outside every repo);
otherwise spell out a `/tmp/...` path directly:

```bash
# 1. Write the issue body to a literal scratch path using your own
#    file-write capability — NOT a shell heredoc (see below). Content is the
#    usual shape:
#      ## Context
#      <where this came up in the session / repro>
#
#      ## Suggested acceptance criteria
#      - [ ] …
#
#      <!-- loom:requested-by login=<login> via=<session|agent> -->
#
#    The last line is the requested-by marker (see "Attribute the requester"
#    below) — the real one, on its own line, outside any code fence.

# 2. Verify the body carries exactly one effective requested-by marker outside
#    code fences; do not build the payload until this exits 0.
awk '/^[[:space:]]*(```|~~~)/ { f = !f; next } !f && /^[[:space:]]*<!-- loom:requested-by login=[^ ]+ via=(session|agent) -->[[:space:]]*$/ { n++ } END { exit (n == 1 ? 0 : 1) }' /tmp/followup-body.md

# 3. Build the create payload, then POST it (REST `core` pool, not GraphQL).
jq -n --arg t "<title>" --rawfile b /tmp/followup-body.md \
  '{title: $t, body: $b, labels: []}' > /tmp/followup-payload.json

gh api --method POST "repos/<slug>/issues" --input /tmp/followup-payload.json --jq '.html_url'
```

**Attribute the requester.** Every newly filed issue body MUST end with exactly
one requested-by marker, written into the scratch body before the payload is
built, for this-repo and upstream targets alike:

`<!-- loom:requested-by login=<login> via=<session|agent> -->`

An operator session uses `login=<operator GitHub login> via=session`; an
agent-originated run uses `login=<initiating role> via=agent`. The token's
authenticated login alone does not establish the requester — never infer a human
from a shared agent token. If the requester cannot be established, leave the
candidates unfiled and list them. Show the marker in step 4's body preview; only
the real marker counts (step 2 of the recipe above fails on zero or more than
one).

**Read before running this step:** `.claude/skills/repo/references/followups-filing.md` (or `.agents/skills/repo/references/followups-filing.md`) — how to resolve `login` and `via`, the
marker's exact placement rules, and why the body goes through `jq --rawfile`
over REST rather than a heredoc.

The payload's `labels` array is where labels would go if a variant ever needed
them — applied atomically with creation, no create-then-label round trip. Leave
it `[]` here, per the labeling note below.

Print the resulting issue URLs. For near-matches the user chose to comment on
instead of file, use the same REST shape (`gh issue comment` is GraphQL-backed
too) and the same literal-scratch-path rule as above — never a `$BODY` /
`$PAYLOAD` variable as the write target:

```bash
jq -n --rawfile b /tmp/followup-body.md '{body: $b}' > /tmp/followup-payload.json
gh api --method POST "repos/<slug>/issues/<n>/comments" \
  --input /tmp/followup-payload.json --jq '.html_url'
```

**Re-check the type immediately before posting**, even if step 3 already
classified it — the comment endpoint accepts a PR number silently, and on a PR
the comment lands in that PR's conversation:

```bash
gh api "repos/<slug>/issues/<n>" --jq '.pull_request != null'   # true => it is a PR
```

**Those two POSTs are the only writes this command makes.** Creating a new
issue, and — when the user explicitly picks it for a match — posting one
comment. `/repo:followups` **never closes, edits, relabels, reopens, assigns,
or otherwise changes the state of an existing issue or pull request**, and
there is no flag, mode, or approval phrasing that unlocks one: it files, or it
reports. If a candidate duplicates an existing **issue**, the row says so and
closing that issue is the user's call, made outside this command. If the match
is a **pull request**, there is nothing to close at all — the work is in
flight. `gh issue close` is not part of this command's vocabulary; a run that
reaches for it has left the command's rules, which is exactly how an approved
PR was closed as a "duplicate" in repo#515.

Leave UNKNOWN / skipped candidates unfiled and list them so nothing is silently
lost.

Filed issues are triaged like any other afterward — this command does not apply
`loom:*` or other pipeline labels.

## Safety Rules

1. **Never file without confirmation** — present the full proposed set (target
   repo, title, body preview, dedup status) and file only what's approved.
2. **Dedup before filing** — check open issues **and pull requests** in each
   target repo; show matches, typed, and let the user decide file / skip /
   comment-on-existing.
3. **Never guess a target repo** — unresolved or ambiguous targets are reported
   as UNKNOWN for the user to name, never filed to a guessed slug.
4. **`--dry-run` files nothing** — pure proposal mode for review.
5. **Reach the forge over REST** — dedup via `gh api search/issues`, file via
   `gh api --method POST repos/<slug>/issues --input <payload>`, and pass issue
   bodies as files (`--rawfile` / `--input`), never as inline heredocs. The
   `gh issue list` / `gh issue create` forms are GraphQL-backed and fail on
   exactly the busy multi-agent repos this command is most useful in.
6. **Scrub before proposing, not before filing** — every candidate targeting
   another repo is scrubbed at authoring time (step 3b) against [[scrub]]'s
   detection classes plus the session-specific ones, and a target whose
   visibility cannot be resolved is treated as public. An issue body is only
   `removable-by-deletion` and a PR comment is `permanent`, so there is no
   after-the-fact fix — the operator noticing in the confirmation table is a
   backstop, never the mechanism.
7. **Warn, never block, on a confidential source filing to a public target** —
   step 3c checks this repo's own root `CLAUDE.md`, `AGENTS.md` and `GEMINI.md`
   (and any `.repo/scrub.toml` opt-in) for a confidentiality/pre-disclosure
   signal; when one is found and
   any row's `Vis` is `public` or `unknown`, step 4 shows a distinct warning
   above the table, additive to the `Vis` column. This is advisory only in the
   default case (no `.repo/scrub.toml` `source_confidential` key) and in the
   boolean `source_confidential = true` case, exactly like the rest of this
   command's confirm-first posture — it never blocks filing and never
   auto-redacts a body in those cases, and an unreadable or ambiguous
   instruction file fails closed to warning rather than silently skipping it.
8. **Hold, don't warn, when the source repo opts into block mode** —
   `.repo/scrub.toml` may set `source_confidential = "block"`, a separate
   structured opt-in from rule 7's boolean/default case. When set, step 4
   marks every `public`/`unknown` row `HOLD — source firewall` by default and
   does not file it under the ordinary set-level confirmation; filing a held
   row requires an explicit per-run operator override naming that row. The
   instruction-file keyword scan alone never selects block mode — only the
   structured `.repo/scrub.toml` opt-in does.
9. **Never act on an existing issue or pull request** — this command **files,
   or it reports**. It never closes, edits, relabels, reopens, or assigns an
   existing item, and its only writes are creating a new issue and posting one
   comment on a match the user explicitly chose to comment on (step 5).
   Approving the step 4 table authorizes filings only; it is never consent to
   close or modify anything. A candidate that duplicates an existing **issue**
   is reported as such and the close is the user's, made outside this command.
   `gh issue close` has no place in this command at any step.
10. **Classify every match by type, and verify the type before using a
    number** — step 3's dedup query must emit the type inline
    (`[PR]`/`[issue]`), not just `html_url`, and every `Dedup` cell states it:
    `near #N (issue)` or `in flight: #N (PR)`. A pull-request match is **in
    flight**, never a "duplicate". Any number arriving from outside that query
    is re-checked with
    `gh api repos/<slug>/issues/<n> --jq '.pull_request != null'` before it is
    reported or commented on — `gh issue view` / `close` / `comment` all accept
    a PR number without saying so — and an item that lists the other in
    `closingIssuesReferences` is an implementation, not a duplicate.
11. **Attribute every filed issue to its requester** — each new issue body
    (this repo or upstream) ends with exactly one
    `<!-- loom:requested-by login=<login> via=<session|agent> -->` marker
    outside any code fence, resolved from the invocation context per step 5:
    the operator's GitHub login with `via=session`, or the initiating role with
    `via=agent`. The token's login alone never establishes the requester.
