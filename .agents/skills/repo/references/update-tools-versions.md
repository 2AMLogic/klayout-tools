# `/repo:update-tools` Reference — Version lookup (step 2)

Moved verbatim from `commands/repo/update-tools.md` (step 2). Read this before running step 2 of the command.

**Dev-mode tools (step 1) skip this comparison entirely** — do not run the
stamped-version-vs-latest check below for them. Instead, check only whether
the **source clone itself** is behind its own remote — that's the one
meaningful staleness a dev install can have, since the install *is* the
source:

```bash
git -C <source> fetch origin --quiet
git -C <source> log --oneline HEAD..origin/HEAD | wc -l    # source clone itself behind?
```

A non-zero count is reported in step 3 as the *source clone* being behind
(fixed with a plain `git -C <source> pull` on that clone) — never as the
*install* being STALE, and never as grounds to offer step 4's update flow.

For each remaining non-dev tool, prefer the local source clone recorded in the
metadata:

```bash
git -C <source> fetch origin --quiet
git -C <source> log --oneline HEAD..origin/HEAD | wc -l    # source clone itself behind?
# Version at origin: VERSION file, package.json, or pyproject.toml on origin/HEAD
git -C <source> show origin/HEAD:VERSION 2>/dev/null
# How far the INSTALLED commit is behind the source's origin/HEAD
git -C <source> log --oneline <installed-commit>..origin/HEAD | wc -l
```

**Verify the slug the remote gives you before using it — a repo move leaves
the old URL redirecting, and nothing else in this step notices.** The
`<owner>/<repo>` the version check (and any issue filing in `/repo:followups`)
reads on the local-clone path comes from that clone's `origin` remote. When
the upstream repo has moved owners, the old remote URL still works — `git fetch` succeeds
through the redirect — so the check would silently compare and file against
the stale owner forever. After reading the slug off the remote, ask the API
what it resolves to:

```bash
gh api repos/<owner>/<repo> --jq .full_name
```

When the returned `full_name` is a different `owner/name` than the slug read
off the remote, use the returned `full_name` for the version check and any
issue filing, and add a report row naming the fix — e.g.
`source clone remote is stale — git -C <source> remote set-url origin <new-url>`.
Report only: this command does not rewrite the consumer's source-clone remote
itself.

**Record three numbers per non-dev tool, not one — version drift, commit
drift, and (for a tool that records per-component versions) its
frozen-component count (step 1).** Version equality alone systematically
under-reports staleness: upstream routinely merges a day of work without
bumping VERSION, so a tool
whose stamped version equals the VERSION at `origin/HEAD` can still be dozens
of commits behind the code that will eventually ship under that same version
number. In a real run that reported two tools `current`, one was 24 and the
other 7 commits behind, and the misleading `current` stood for a whole working
day until upstream happened to cut a release (repo#291). So carry all three
into step 3:

1. **Version drift** — the metadata's installed `version` vs the VERSION at
   `origin/HEAD` (the comparison already shown above).
2. **Commit drift** — `git -C <source> log --oneline <installed-commit>..origin/HEAD | wc -l`,
   where `<installed-commit>` is the metadata's `commit` field. That field is
   tracked, per-tool, install-time metadata required by the [contract][contract]
   (**C5**), so it is already available from step 1 — no new metadata is needed.
   Use the tool's key variant where it differs (`kct_commit` for kicad-tools,
   `loom_commit` / `anvil_commit` for legacy inline shapes).
3. **Frozen-component drift** — the count of per-component entries the tool
   itself records as not-at-the-stamped-version. Today only Anvil reports this
   (`skipped_overrides` + `skill_versions`, step 1); every other family member
   (Loom, Repo Skills, kicad-tools) has no per-component surface, so its frozen
   count is structurally `0`, **not** `unknown` — this dimension never widens
   the "could not evaluate" surface for a tool that simply does not have it.
   This dimension needs **no source clone and no remote fetch** — it is a
   self-consistency check on the tracked manifest, so it is computable for
   every Anvil install including the `source unknown` / `source_mode: "git"`
   cases where both dimensions above come back unknown. It is also the one
   dimension the GitHub fallback below does not lose.

**Commit drift is only computable when both inputs exist.** It needs a local
source clone *and* a recorded installed commit that the clone can actually
resolve. Record the distance as **unknown** — and report the tool on the
version comparison alone — whenever any of these holds:

- the source clone is missing, or was never resolved (the `source_mode: "git"`
  and "source unknown" paths in step 1), so the GitHub fallback below is the
  only comparison available;
- the metadata predates the `commit` field, or the field is empty;
- the clone cannot resolve the recorded commit (upstream force-pushed or
  rebased it away).

Verify resolvability before measuring, rather than trusting `wc -l` on a failed
`git log`:

```bash
git -C <source> cat-file -e <installed-commit>^{commit} 2>/dev/null \
  || echo "installed commit not in source clone — commit drift unknown"
```

Never report an uncomputable distance as `0 commits behind`, and never drop the
caveat silently: a bare `current` that was never actually checked against the
source HEAD is the exact failure this comparison exists to remove.

If the source clone no longer exists, fall back to the GitHub API — **read the
version file on the default branch first, tags/releases only as a last
resort.** Tags routinely lag the version file by a wide margin (observed on
`2AMLogic/loom`: latest tag `v0.18.0` against `VERSION` `0.18.121` at
`origin/HEAD` — 121 patch versions of drift) because installers read
`VERSION` / `package.json` / `pyproject.toml`, never tags, so a tags-first
comparison would confidently report a version dozens of releases stale as
"latest."

1. **Preferred: the version file at `origin/HEAD` via the Contents API** — try
   the same file list step 2's local-clone path already checks, in order,
   stopping at the first that resolves:

   ```bash
   gh api repos/<owner>/<repo>/contents/VERSION --jq .content 2>/dev/null | base64 -d
   # or, if VERSION doesn't exist in that repo:
   gh api repos/<owner>/<repo>/contents/package.json --jq .content 2>/dev/null | base64 -d
   gh api repos/<owner>/<repo>/contents/pyproject.toml --jq .content 2>/dev/null | base64 -d
   ```

2. **Last resort, only if none of those files exist: tags or the latest
   release** — `gh api repos/<owner>/<repo>/tags --jq '.[0].name'` or the
   latest release. Tags are **not authoritative** on this path: if the tag is
   *older* than the tool's installed version, that means the tag lags, not
   that the install is ahead. Report that case as `UNKNOWN` — never `STALE` —
   since a naive string/semver comparison against a lagging tag would falsely
   flag an up-to-date install as behind.
3. **If neither works**, mark the tool UNKNOWN rather than guessing.

**Commit drift stays unknown on this path.** There is no local source clone to
diff against `<installed-commit>`, so this fallback only ever produces the
version-drift number — never attempt to compute or report a commit-drift
count here (see the "Commit drift is only computable" rule above, which
already lists "the source clone is missing" as one of the unknown cases).

**Frozen-component drift does not stay unknown on this path** — it reads the
tracked manifest, not the clone, so keep computing and reporting it here. It is
the only one of the three dimensions that survives a missing source clone
intact.

[contract]: https://github.com/2AMLogic/repo/blob/main/INSTALLER-CONTRACT.md
