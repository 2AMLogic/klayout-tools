# `/repo:links` Reference — Install-template trees

Moved verbatim from `commands/repo/links.md` (`## Install-template trees`). Read this before running that section; it only applies when `.repo/link-roots.json` declares a mapping.

### The declaration

Read the mapping from `.repo/link-roots.json` (same `.repo/` convention as
[[release]]'s policy file and [[scrub]]'s allowlist). Keys are template-tree
paths relative to this repo's root; values are the destination prefix relative
to the installed repo's root, where `""` means the destination root:

```json
{
  "defaults/.loom": "",
  "defaults/docs": ".loom/docs",
  "defaults/.claude/commands/loom": ".claude/commands/loom"
}
```

**Absent the file — or given an empty object — nothing in this section runs and
resolution is exactly the two-base rule above.** No tree is ever treated as a
template by inference from its name (`defaults/`, `template/`, `skeleton/`), and
no finding is suppressed by default. A guessed mapping hides real broken links,
which is the one failure mode worse than the noise this section exists to
remove.

### Resolution order

For a link with target `P` in a file `F`, try the bases in order and stop at the
first that resolves:

1. **In place** — `dirname(F)/P`.
2. **Repo root** — `P`.
3. **Install mapping** — only when `F` sits under a declared template tree.

Bases 1 and 2 apply only to a candidate that stays inside the repo toplevel —
the same lexical escape-detection rule from the two-base section above. A
candidate that still begins with `..` after normalization skips both bases
and falls through to base 3 (if `F` sits under a declared template tree) and
then to the sibling-repo base, exactly as it does outside a template tree.

The third base takes two steps, because the destination layout does not exist in
this repo:

- **Forward.** Find the declared tree `T` that is the longest path-prefix of `F`,
  with destination `D`. The file's installed path is `D/relpath(F, T)`. Resolve
  `P` against that installed path's directory (and against the destination root)
  to get the **installed target** `Q` — the path the link points at *after*
  installation.
- **Reverse.** `Q` names a location in the installed repo, so map it back to
  find what would be installed there. For each declared `T' → D'` whose
  destination `D'` is a path-prefix of `Q`, the candidate source is
  `T'/relpath(Q, D')`; when `D'` *equals* `Q` — a link that points at the
  destination directory itself — the candidate is `T'`. Try candidates
  **longest `D'` first**, and try literal `Q` as well (some destinations also
  exist here, as installed copies). The link resolves if **any** candidate
  exists on disk: a candidate that is absent is skipped and the search
  continues, and only an exhausted candidate list is a finding.

Worked example — the report that produced this rule. `defaults/.loom/CLAUDE.md`
links to `.loom/docs/troubleshooting.md`. In place that is
`defaults/.loom/.loom/docs/troubleshooting.md`, which is missing; from the repo
root it is `.loom/docs/troubleshooting.md`, missing in a repo that has not
installed itself. Forward: `defaults/.loom → ""`, so the file installs to
`CLAUDE.md` at the destination root and the installed target is
`.loom/docs/troubleshooting.md`. Reverse: the longest matching destination is
`.loom/docs → defaults/docs`, giving `defaults/docs/troubleshooting.md` — which
exists. Resolved via install mapping; not a finding. All 22 findings in that run
were this shape, and all 22 were wrong.

Longest-first ordering in the reverse step is an **attribution** rule, not a
correctness one. Because the step resolves on *any* existing candidate, the
ordering cannot change a resolved-vs-`MISSING` verdict — an absent candidate is
skipped, not fatal. What it changes is *which* declared tree is named as the
source that satisfies the link — the disclosure below. `""` is a path-prefix of
*every* path, so wherever `defaults/.loom/.loom/docs/…` does happen to exist a
shortest-first search credits `defaults/.loom` for a target that
`.loom/docs → defaults/docs` is what actually installs. Longest `D'` is the most
specific mapping, and the most specific mapping is the one that owns the
installed path, so it is the one to report.

The verdict-changing longest-prefix rule is the **forward** step's. There
exactly one `T` is chosen, and that choice fixes the installed path and
therefore `Q` itself: taking a shorter prefix where a longer declared tree also
contains `F` resolves the link against the wrong destination and can turn a
healthy link into a finding. An asymmetric mapping — where a tree installs
*above* one of its own siblings — is the normal case, not the corner case, so
nested declarations and multi-candidate reverse steps both see real traffic.

### It adds a base; it never deletes a finding

A link inside a template tree that resolves under **none** of the three bases is
still reported, at the same severity it would carry anywhere else. Name the
bases that were tried, so a reader can tell "genuinely missing" from "mapping is
wrong":

```
| 88 | .loom/docs/gone.md | MISSING (in place, repo root, and via defaults/.loom -> <dest root>) |
```

### Report what the mapping did

A mapping is repo-authored configuration, so it can be wrong — and a wrong
mapping fails by *hiding* errors, which is invisible unless the report shows its
work. Any run that loads `.repo/link-roots.json` prints a mapping table
alongside the findings, whether or not there were findings:

```
### Install mappings (.repo/link-roots.json)
| Template tree | Installs to | Links resolved |
|---|---|---|
| defaults/.loom | <dest root> | 19 |
| defaults/docs | .loom/docs | 3 |
| defaults/.claude/commands/loom | .claude/commands/loom | 0  <- declared, never used |
```

Two rows of that table are findings in their own right:

- A declared tree that is **not a directory** in this repo — a stale or
  misspelled key. It can never resolve anything; report it.
- A declared tree that resolved **0** links while its files do contain relative
  links — either the mapping is wrong or the tree is not a template tree. Report
  it as a question, don't assume which.

Per-link disclosure follows the same rule as the two-base case: name the base
whenever it is not the file's own directory. A mapping-resolved link reads
**resolved via install mapping (`defaults/.loom` -> `<dest root>`,
source `defaults/docs/troubleshooting.md`)**, never a bare "ok" — the whole
point is that a mapping-resolved link and an in-place one are distinguishable
at a glance. The mapping named is the **forward** one (the tree the linking file
sits in, which is also the tree the table's "Links resolved" column counts
against); the **source** is the reverse candidate that was found, chosen by the
longest-`D'` attribution rule above. Print both: they are frequently different
trees, and a wrong mapping is easiest to spot in the pair.

### Fixing a link inside a template tree

Template files are this repo's source of truth, so unlike §5's vendored files
they are editable. But the corrected path must be written in **destination**
coordinates, exactly like the link it replaces: compute the fix against the
installed layout, then write it as the destination sees it. A fix written in
source coordinates resolves here and breaks in every repo the template installs
into — a silent regression this command would then report as healthy. When the
two coordinate systems disagree about what the fix is, report it instead of
editing.
