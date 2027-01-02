---
name: "links"
description: "Validate internal cross-references — markdown links, CLAUDE.md paths, skill graph edges"
domain: repo
type: command
user-invocable: true
disable-model-invocation: true
---

# /repo:links — Link Checker

Validate that internal cross-references across the repo actually resolve.
Catches broken links from reorganization, renames, and deletions.

This is the cross-reference layer of [[docs]]. Use it directly when that's all
you want to check; use [[docs]] for the full documentation sweep.

## Usage

```
/repo:links                    # Full repo — fix unambiguous links, report as you go
/repo:links CLAUDE.md          # Check one file
/repo:links .claude/           # Check skill/command files
/repo:links --ask              # Review findings and confirm before fixing
```

## What It Checks

### 1. Markdown Links
Scan all `.md` files for `[text](path)` links where `path` is a relative file
path (not a URL). Verify the target exists on disk.

**Strip code before scanning.** Remove fenced blocks and inline code spans from
the text first — a `[text](path)` inside backticks is a description of a link,
not a link:

```python
text = re.sub(r'```.*?```', '', text, flags=re.S)   # fenced blocks
text = re.sub(r'`[^`]*`', '', text)                  # inline spans
```

Without this the checker flags the sentences in this very file, and in
[[audit]], that explain what it looks for. A checker that reports its own
documentation as broken is not a checker anyone keeps running.

Skip:
- External URLs (http://, https://)
- Anchor-only links (#section)
- Image URLs from external services

**Resolve against two bases, and only report a link that fails both.** A
relative path can legitimately be written against either the file's own
directory or the repo root, and both conventions are in active use:

1. the directory of the file containing the link
2. the repo root

**Both bases resolve only candidates that stay inside the repo toplevel.**
Normalize `dirname(F)/P` (base 1) and `P` (base 2) lexically — collapse `.`
and `..` path components without touching the filesystem, never
`realpath`/`readlink -f` — and check whether the normalized result still
begins with `..`. A candidate that does is not tried as base 1 or base 2 at
all, even when a file happens to exist at that escaping path on disk: it is
handed to the sibling-repo base (see **Sibling-repo relative links** below)
instead. An escaping candidate that resolves anyway is a citation into
another repo silently reported as if it were in place — undisclosed proof it
crossed a repo boundary, exactly the gap this restriction closes. Detection
must stay lexical: resolving symlinks (`realpath`/`readlink -f`) would deport
a symlinked directory that stays inside the repo to the sibling base by
mistake, since a symlink target can differ from its lexical path without the
link itself ever leaving the repo.

Report the link only when the target is missing under **both**. State which
base resolved it when the answer is not the file's own directory, so a reader
can tell a convention from a coincidence. Silently assuming the file's own
directory is what produced 28 wrong findings in a single run against
`.loom/CLAUDE.md`, whose links are root-relative and all correct.

**Install-template trees get a third base — their installed destination.** Some
repos ship a tree whose whole purpose is to be copied somewhere else: an
installer's `defaults/`, a cookiecutter skeleton, a `contrib/` dotfile tree.
Those files' links are written to resolve **where the file lands**, so resolving
them in place is wrong by construction and every link in the tree reports
broken. This third base applies only when the repo declares the mapping — see
**Install-template trees** below for the declaration file, the resolution order,
and what the report must say about it.

### 2. Instruction-File References (`CLAUDE.md`, `AGENTS.md`, `GEMINI.md`)
CLAUDE.md files typically list key file paths (reference tables, "see X"
pointers). Verify every path mentioned resolves. This is **critical**
severity — these are the primary navigation paths for agents.

The same check, at the same **critical** severity, applies to the other
instruction files a repo may carry — `AGENTS.md` and `GEMINI.md` at the root or
in a subdirectory, and `.agents/rules/*.md`. Each is loaded into an agent's
context the way a `CLAUDE.md` is, so a path that does not resolve in one is
the same defect.

Critical severity is exactly why the two-base rule above matters most here. **A
CLAUDE.md is loaded into an agent's context and its paths are read from the repo
root**, not from wherever the file happens to sit, so root-relative is the
correct convention in one — not a defect. Resolving a CLAUDE.md link only
against its own directory turns the highest-severity class in this checker into
the one most likely to be wrong.

A CLAUDE.md inside an **install-template tree** is the sharpest form of this: it
is simultaneously the highest-severity class and a file whose paths are written
for a repo root that is not this one. Two bases are not enough for it — see
**Install-template trees** below.

### 3. Skill/Command Cross-References
If the repo has `.claude/skills/` and `.claude/commands/`:
- Every `[[wikilink]]` in a SKILL.md has a corresponding command `.md` file
  in the same domain
- If a `.claude/skill-graph.json` exists: every node references a file that
  exists, and every edge connects two valid nodes

The `.agents/` surface gets the same treatment: every command path named in
`.agents/hooks.json` must point at a file that exists, and file references
inside `.agents/skills/*/SKILL.md` and `.agents/rules/*.md` resolve against the
same two bases as any other file.

### 4. Nested Instruction-File References
Subdirectory `CLAUDE.md`, `AGENTS.md` and `GEMINI.md` files — and the rule
files under `.agents/rules/*.md` — often list key files relative to their own
directory. Verify those paths resolve — against that directory **and** the repo
root, per the two-base rule, plus the install-mapping base when the file sits
inside a declared template tree. Both conventions appear in nested files, and
which one a given file uses is not knowable from its location.

### 5. Vendored and installer-managed files
A file under a tool's dot-directory (`.loom/CLAUDE.md`, `.loom/AGENTS.md`,
`.anvil/CLAUDE.md`, and
anything else written by an installer) is **reported but never edited in
place**, even when the fix is unambiguous and `--ask` is not in play. The next
install overwrites the edit, so a fix there is silently temporary and the
finding returns. The same goes for a skill an installer generates into the
shared `.agents/skills/` namespace — `.agents/skills/repo*/SKILL.md`,
`.agents/skills/loom-*/SKILL.md`: each is a rendered copy of a command file,
so a fix there is overwritten by the next install or resync too.

Report these in their own group, name the upstream repo that owns the file, and
say the fix belongs there. Same reasoning as [[scrub]]'s handling of findings
inside vendored trees.

## Install-template trees

A template tree is the mirror image of §5's vendored tree: not a copy this repo
received, but the original this repo *sends*. Its links are addressed to the
destination, and nothing about a directory's name says so — only the repo knows.

**Read before running this section:** `.claude/skills/repo/references/links-install-templates.md` (or `.agents/skills/repo/references/links-install-templates.md`) — the `.repo/link-roots.json` declaration, the three-base resolution order, how the mapping is reported, and how to fix a link inside a template tree. If `.repo/link-roots.json` is absent or `{}`, nothing in this section runs and resolution is exactly the two-base rule above; no tree is ever treated as a template by inference from its name, and no finding is suppressed by default.

## Sibling-repo relative links

A relative link that resolves **outside the repo root** is not automatically
broken. In a multi-repo workspace where the documentation discipline is "cite,
don't restate", docs cite files in checked-out sibling repos this way — e.g. a
strategy doc linking `[session note](../../notes/sessions/2026-07-30.md)` to a
working-session note in a sibling checkout. These citations are the
load-bearing provenance trail behind a decision, so this repo treats them as a
fourth resolution base rather than silently skipping them or flagging every one
as broken.

**Read before running this section:** `.claude/skills/repo/references/links-sibling-repos.md` (or `.agents/skills/repo/references/links-sibling-repos.md`) — the `.repo/link-siblings.json` declaration, the fourth resolution base, the distinct `sibling repo not present — unverifiable` status, and the worked example. Absent that file, behavior is unchanged: siblings are never inferred from a directory's name or shape, and a link missing under every base is still reported.

## Interaction

Group findings by source file:

```
## CLAUDE.md — 2 broken links

| Line | Target | Status |
|------|--------|--------|
| 42 | docs/setup.md | MISSING (removed?) |
| 87 | legacy/MIGRATION.md | MISSING (renamed?) |

## packages/core/CLAUDE.md — 1 broken link
...
```

For each broken link, find the most likely correct target (fuzzy match on
filename). When there's a single confident match, fix the link and report it;
when the match is ambiguous or no target exists, report it for a human call.
Under `--ask`, propose every fix and confirm before editing.

### Precision is itself a finding

When a run produces many findings and few actionable ones, **say so on its own
line** rather than printing the list and moving on:

```
30 findings, 0 actionable — 2 were code spans, 28 resolve from the repo root.
Check the resolution rules before acting on this report.
```

A high false-positive rate is a defect in the checker, not a property of the
repo, and it is the more useful signal of the two. The cost of a noisy run is
not the wasted minute — it is that a check returning 100% noise on a healthy
repo teaches people to skim past its output, which is expensive the first time
it is right.

### Verify after write

Fixing a link is not proof the fix survived. A concurrent writer — another
agent working in the same clone, a background `git stash` or `git checkout --`,
a pre-commit hook, a Loom sweep quarantining the primary clone's working tree —
can revert a file between the moment you fix it and the moment you report it,
leaving this command claiming a fix that is no longer on disk.

So immediately after applying each fix, and **before counting it as applied**,
re-read the changed region of the file and confirm your specific edit is
present. `git diff -- <path>` / `git status --porcelain -- <path>` is a cheap
first pass, but only proves the path differs from HEAD — it cannot distinguish
your edit from someone else's, so it must not be the sole check when the file
may carry other uncommitted changes.

This check is **unconditional** — run it whether or not you have any reason to
suspect a concurrent writer. Detecting a daemon first would be racy (one can
start right after the check), and in a repo with no concurrent writer the check
always finds the edit still applied, so nothing about the reported output
changes.

If a fix is gone on re-check, report it on its own line as **reverted after
apply — needs re-run**. Do not silently re-apply it, and do not count it in the
fixed total — that total must only ever include edits confirmed still on disk.

### Loom-managed repo: land fixes where a sweep cannot take them

The check above catches an edit reverted *during* the run. It cannot catch the
likelier failure in a Loom-managed repo, which happens *after* it: a sweep runs
`check-main-clean.sh --quarantine`, which polices the **primary checkout's
working tree as a whole** — not the branch it happens to be on — and stashes
every uncommitted delta it finds (stash label
`loom-quarantine: run=<sweep-id> issue=<N>`), so the fixes this command reported
as applied are off disk minutes later. Branching does not help — the quarantine
is branch-blind.

**The destination ladder lives in one place: [[docs]] → "Loom-managed repo: land
fixes where a sweep cannot take them".** Follow it exactly as written — the
`loom_managed` detection, the four destinations in order (dedicated issue
worktree / `chore/repo-hygiene-<date>` branch + PR in a worktree off
`origin/<default>` when the default branch is PR-protected (or the repo is Loom-managed) or the operator asks
/ commit on an otherwise-clean current branch / uncommitted plus a warning), the
`.loom-managed`-sentinel rule for the hygiene worktree, and the quarantine
recovery path. It is not restated here so the two copies cannot drift apart.

Two substitutions are yours, and only these two. **Decide the destination before
applying the first fix** and report it once, up front:

- The one-line warning under the last arm names link fixes:

  ```
  Loom-managed repo: uncommitted link fixes in the primary checkout can be quarantined by a sweep — commit or stash them now.
  ```

- **Name the destination in the report, not just the count** — with this
  command's own noun:

  ```
  Links: 2 fixed on feature/issue-448 (worktree .loom/worktrees/issue-448, a1b2c3d)
  Links: 2 fixed on chore/repo-hygiene-2026-09-30 (worktree .loom/worktrees/repo-hygiene-2026-09-30, a1b2c3d) — main protected; push + PR offered
  Links: 2 fixed, committed on main (a1b2c3d)
  Links: 2 fixed — uncommitted, at risk
  ```
