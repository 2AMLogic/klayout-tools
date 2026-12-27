# `/repo:update-tools` Reference — Report (step 3)

Moved verbatim from `commands/repo/update-tools.md` (step 3). Read this before printing the report.

```
TOOL PACKAGES
=============
| Tool        | Installed        | Latest  | Status      |
|-------------|------------------|---------|-------------|
| loom        | 0.9.1 (Jun 4)    | 0.10.6  | STALE       |
| anvil       | 0.11.6 (Jul 1)   | 0.11.6  | current, but 14 skill(s) frozen behind (memo 0.10.1, deck 0.10.1, …) |
| other-tool  | 1.2.0 (commit abc1234) | 1.2.0 | current, but 24 commits behind source HEAD |
| repo-skills | 0.8.0 (Aug 9)    | —       | dev (symlinked to /Users/you/GitHub/repo) |
| kicad-tools | 2.3.0 (May 20)   | ?       | source repo missing — clone it? |
| some-tool   | 1.2.0 (Jun 30)   | ?       | sidecar missing — re-run installer? |
```

**For tools compared against a source in step 2**, version equality by
itself is not "current" — resolve the status from *all three* numbers step 2
recorded, in this precedence order:

| Version vs `origin/HEAD` | Frozen components (step 2.3) | Installed commit vs `origin/HEAD` | Status |
|--------------------------|------------------------------|-----------------------------------|--------|
| behind | not consulted | not consulted — version drift already decides it | `STALE` |
| equal | N > 0 | M > 0 commits behind (still computed) | `current, but N skill(s) frozen behind (<name> <ver>, …); also M commits behind source HEAD` |
| equal | N > 0 | 0 or not computable | `current, but N skill(s) frozen behind (<name> <ver>, …)` |
| equal | 0 | 0 commits behind | `current` |
| equal | 0 | N > 0 commits behind | `current, but N commits behind source HEAD` |
| equal | 0 | not computable (step 2) | `current (commit drift unknown — <why>)` |

**Never report a bare `current` for a tool with a non-zero frozen count.** That
is the failure anvil#1320 reported: the released version genuinely matches, so
every version-only and commit-only check says `current`, while the tree's actual
*content* sits at an older release — the version marker answering confidently
and wrongly, over a tree 467 files behind. It ranks **above** commit drift in the
precedence table because it is a strictly larger, already-confirmed gap: commit
drift is unreleased work the install has not yet taken, frozen components are
*released* work the install explicitly declined. Name the frozen components and
their versions inline (truncate with `…` past three) so the operator can see the
scale without re-reading the manifest; a component whose version is unrecorded
(pre-anvil#633 manifest, step 1) is named with `unknown` rather than the
top-level number.

**Release-path installs (squad).** For a local release directory, use
`current (commit drift unknown — source is a release install, not a source clone)`
when versions match. For a mirror-only receipt, use `no source clone` as the
reason commit drift is unknown. Use the resolved slug for the GitHub
version-file fallback and label the target as inferred when it came from
the known-package map.

A frozen count of zero is a real `0`, not an `unknown` — the manifest's
`skipped_overrides` is authoritative and requires no remote lookup — so this row
never degrades into the "could not evaluate" wording the commit-drift row needs.
For a tool family member with no per-component surface at all (Loom, Repo
Skills, kicad-tools today), the count is `0` by construction and this row simply
never fires; do not invent a per-component check for a tool that records none.

The `N commits behind source HEAD` row is what the *earlier* (repo#291)
distinction exists for. It is **not** a claim that the install is broken — the
released version really does match — it says the
source has merged work that has not been cut into a release yet, which the
operator can take right now (step 4) because the installers are idempotent.
Reporting it as a plain `current` is what hid 24 unreleased commits for a full
working day (repo#291), and it is why "is this tool even included in the check?"
was a reasonable question to ask of a report that *had* included it.

When the commit distance is non-zero, put the installed short SHA in the
`Installed` cell (`1.2.0 (commit abc1234)`) instead of the install date, so the
operator can run the `git -C <source> log` range themselves without re-reading
the metadata file. `STALE` rows do not need a commit count appended: the version
bump is already the actionable signal there. The `<why>` in the unknown row is
the specific reason from step 2 (`no source clone`, `no recorded commit`,
`commit not in source clone`) — never an unqualified `current`.

The last two rows are **different** failure modes, so report them distinctly:
`source repo missing` means the recorded source clone path no longer exists on
disk, while `sidecar missing` is the signature check above (installed here once,
but the machine-local pointer is gone — typically deleted by pulling an
untracking commit, repo#96). It never applies to an `.agents/skills/<tool>/`
receipt on its own: a mirror has no sidecar by design (step 1), and a tool
seen only through its mirror reports `commit drift unknown — no source clone`.
For Loom, report `source repo missing` for a stale
`.loom/loom-source-path` and tell the user to refresh that sidecar with the
current clone path. If the sidecar is absent and C6's signature applies, append
C6's missing-sidecar suggestion. Include the applicable diagnostic alongside
the version result even when the GitHub lookup succeeds. On the metadata
fallback, include `commit drift unknown — no source clone` for every result.

**A dev-mode tool (step 1) always gets its own `dev (symlinked to <source>)`
status row — never `current`, never `STALE`, and never the commit-drift or
frozen-component statuses above.** The four-status table is the *non-dev* path
only: a dev install has no stamped copy to be behind its source, so its source
clone's own distance from
its remote is reported inside the `dev (…)` row (below), not as
`current, but N commits behind source HEAD`. `current` would only be a
coincidence for a symlinked install (the files are the source, not a copy that
happens to match it), and reporting it that way hides from the operator that
this install is not an ordinary copy. Leave `Latest` as `—`: there is no
"latest for this install" to compare against, only the source clone's own
position relative to its remote. If step 2 found the source clone itself
behind its remote, fold that into the same row instead of a separate STALE
row, e.g.:

```
| repo-skills | 0.8.0 (Aug 9)    | —       | dev (symlinked; source clone 3 commits behind origin) |
```

That is actionable (`git -C <source> pull`) without implying the *install*
needs — or can receive — an update.

Where a changelog exists in the source repo, summarize what changed between
the installed and latest versions for non-dev tools.
