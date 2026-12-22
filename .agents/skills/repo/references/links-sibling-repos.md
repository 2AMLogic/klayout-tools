# `/repo:links` Reference — Sibling-repo relative links

Moved verbatim from `commands/repo/links.md` (`## Sibling-repo relative links`). Read this before running that section; it only applies when `.repo/link-siblings.json` declares siblings.

### The declaration

Read the mapping from `.repo/link-siblings.json` — a **different** file from
[[links]]'s own `link-roots.json` (that one maps a tree inside this repo to a
destination inside this repo; this one maps a sibling name to a location
outside this repo), same `.repo/` convention as [[release]]'s policy file and
[[scrub]]'s allowlist, and the same flat-map **shape** as `link-roots.json`
itself:

```json
{
  "notes": "../notes",
  "kicad-tools": "../kicad-tools",
  "anvil": "../anvil"
}
```

Keys are sibling names, used in disclosures. Values are each sibling's
**location**, relative to this repo's root — almost always `"../<name>"`, the
directory that contains this repo's checkout and its siblings. A location need
not be a direct child of the workspace parent: `"archive": "../notes/archive"`
declares a sibling nested inside another sibling's own checkout, which the
earlier `{"parent": "..", "siblings": [names]}` shape could not express at
all — every declared sibling there had to be `parent`'s direct child. A
relative link whose normalized target does not fall under any declared
location is out of scope for this check entirely — not reported as broken,
not reported as unverifiable, simply not a workspace citation this repo
recognizes. **Absent the file — or given an empty object — nothing in this
section runs and out-of-repo links are handled exactly as they are today**,
under the existing two-base rule alone. No sibling is ever inferred from a directory
name or shape, same discipline as `.repo/link-roots.json`'s "no tree is ever
treated as a template by inference from its name".

### Resolution order

Bases 1-2 (and the install-mapping base 3, where declared) resolve only
candidates that stay inside the repo toplevel — see the escape-detection rule
under **What It Checks** above. A link target `P` in file `F` whose base-1
candidate escapes (normalizes to a path that still begins with `..`) is
checked against this **fourth base** before being reported. An in-repo
candidate that simply fails every earlier base — genuinely missing, never
escaping — is a normal `MISSING` finding and never reaches this section; that
is what keeps this base from re-litigating ordinary broken links.

1. Normalize `dirname(F)/P` lexically to get `Q` — the same escaping
   candidate bases 1-2 declined to resolve. `Q` is recomputed here rather than
   reused, since whether a given link reaches this base at all depends on
   that same escape check.
2. Match `Q` against the declared sibling **locations**, each normalized the
   same lexical way, and pick the sibling whose location is the **longest**
   matching path-prefix of `Q` — the most specific declared sibling wins, the
   same "longest wins" discipline as `link-roots.json`'s reverse step (see
   **Install-template trees** above). There it is only an attribution rule;
   here it changes the verdict: crediting a shorter, present sibling for a
   target that actually belongs to a longer, absent nested sibling reports
   the nested sibling's absence as a false `MISSING` in this repo instead of
   the correct `unverifiable`. If no declared location matches, this base
   does not apply — report as before.
3. If the matched sibling's declared **location exists on disk** as a
   directory, validate `Q` exactly like an internal link: exists -> resolved
   via sibling repo `<name>`; missing -> a normal broken-link finding, not a
   false positive — the sibling *is* here, so a missing target means the
   citation is genuinely stale.
4. If the matched sibling's declared **location does not exist on disk**, the
   link is unverifiable, not broken — this machine cannot tell whether the
   target exists. Report it as **`sibling repo not present — unverifiable`**,
   a distinct status from `MISSING`. This is the same "different failure modes
   get different rows" discipline [[update-tools]] uses for `source repo
   missing` vs. `sidecar missing` (see [[update-tools]] step 3) — folding
   "sibling absent" into `MISSING` would turn every machine without every
   sibling checked out into a wall of permanent false positives.

### Report

Sibling-repo links get their own status values, distinguishable at a glance
from `MISSING`:

```
| Line | Target | Status |
|------|--------|--------|
| 12 | ../../notes/sessions/2026-07-30.md | resolved via sibling repo `notes` |
| 45 | ../../notes/sessions/2026-06-01.md | MISSING (sibling `notes` present, file not found — renamed?) |
| 61 | ../../kicad-tools/docs/setup.md | sibling repo not present — unverifiable (declared, no checkout at `../kicad-tools`) |
```

Never fold the third row into the first two — a machine without every sibling
checked out would otherwise show permanent false-positive noise on every run,
the exact "precision is itself a finding" failure this checker already guards
against for install-mapping.

### It adds a base; it never deletes a finding

Same rule as install-template trees: a link that resolves under none of the
bases tried is still reported, at the same severity it would carry anywhere
else. A declared sibling that resolved 0 links, or whose declared location is
present on disk but never referenced, is reported the same way a
zero-resolution `link-roots.json` entry is — as a question, not silently
ignored.

### Worked example

A strategy doc at `workspace/repo-a/docs/strategy.md` links
`[session note](../../notes/sessions/2026-07-30.md)`. Normalized against the
file's own directory that is `workspace/notes/sessions/2026-07-30.md` —
outside `repo-a`'s root entirely, so base 1 does not apply (the candidate
escapes) and, absent a sibling declaration, the two-base rule alone reports it
`MISSING`. With `repo-a/.repo/link-siblings.json` declaring
`{"notes": "../notes"}`:

- If `workspace/notes/` is checked out and the session file exists, the link
  resolves via sibling repo `notes` — not a finding.
- If `workspace/notes/` is checked out but the file is gone (renamed, deleted),
  it's a genuine `MISSING` finding — the provenance trail really is broken.
- If `workspace/notes/` is not checked out on this machine at all, the link is
  `sibling repo not present — unverifiable` — not a false positive.
