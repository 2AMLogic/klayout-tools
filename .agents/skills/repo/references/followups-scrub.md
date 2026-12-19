# `/repo:followups` Reference — Scrub details (step 3b)

Moved verbatim from `commands/repo/followups.md` (step 3b). Read this before running that step.

## Why the scrub runs at authoring time

Candidates are mined from a **private working session**; every target that is
not this repo is someone else's repo, usually a **public** one. That is a
visibility boundary crossing, and it happens at *authoring* time — by the time
a body reaches the confirmation table in step 4 the sensitive value is already
written into it. In a live run (2026-08-11) the drafted upstream bodies carried
the consumer org/repo name, exact fleet sizes, and per-session operational
counts, and came out only because the operator happened to read them before
approving.

Filing is also the point of no return. Per [[scrub]]'s removability table an
issue body is `removable-by-deletion` — editing it leaves the original in
`userContentEdits`, publicly queryable — and a PR comment is `permanent`. There
is no post-filing redaction that actually removes anything, so the scrub has to
happen here, before the set is proposed.

## Detection classes, visibility bars, citation style, HOLD

**Reuse [[scrub]]'s detection classes — do not restate them here.** Read every
candidate's title and body against the **Detection classes** table in [[scrub]]
— credentials, cloud resource IDs, identity, affiliated entities,
network topology — and apply that command's per-class triage as written there,
including the affiliated-entity names and aliases it reads from this repo's
`.repo/scrub.toml` (absent that file, that one class has nothing to match on,
and the rest still apply). This step deliberately adds no rules of its own to
those classes and keeps no second copy of them — two copies drift, and the
copy living in the consuming command is the one nobody updates. Two things
differ from a [[scrub]] run: the surface is **unpublished draft text** rather
than the repo, and a finding is **rewritten before the draft is shown**, not
merely reported.

Three classes are specific to session-mined text and exist only in a draft, so
[[scrub]]'s table does not cover them:

| Session-specific class | Examples | Rewrite as |
|---|---|---|
| Consumer identity | the consumer org/repo slug and its aliases, branch/worktree names, machine paths (`/Users/<name>/…`, `/home/<name>/…`), hostnames, account names | "a consumer repo"; a repo-relative path |
| Environment fingerprint | fleet/pool/agent counts, token-pool size, per-session operational counts, timings precise enough to identify the host | drop, or go qualitative — "repeatedly", "on a busy multi-agent host" |
| Session identifiers | session / run / sweep IDs, agent or terminal names, transcript paths, issue and PR numbers belonging to a private repo | drop |

**The bar follows the target's visibility**, which is why step 4 shows it:

- **public** — the full bar above. Every word is world-readable and permanent.
- **private** — a lower bar, not an exemption: the reader set is still not this
  session's. Credentials and third-party identity never travel; an environment
  fingerprint usually may.
- **unknown** — a visibility lookup that failed is treated as **public**. Fail
  closed; an unresolved target is never given the private bar by default.

**Preferred citation style for a public target: point at the value, never quote
it.** When a candidate genuinely has to reference something sensitive, cite it
by `path:line` in a file the *receiving* maintainer can open — their own repo's
tree — and describe the value's shape instead of reproducing it:

```
Prefer:  the fallback path is hardcoded at scripts/spawn.sh:212 rather than read from config
Avoid:   the fallback path is hardcoded as "/Users/<name>/work/<org>-infra/bin/spawn"
```

This is the same posture [[scrub]] takes with its own findings — report the
location and the class, never the value — and it keeps the body actionable:
the maintainer opens the line in their own checkout. When the value lives only
in the consumer's tree, which the maintainer cannot open, name the file's
**role** ("the consumer's installed metadata file") rather than its path.

A candidate that cannot be written at all without a sensitive value is **not
quietly dropped and not filed as drafted** — carry it into step 4 marked `HOLD
— needs redaction` and let the user decide, exactly as an UNKNOWN target is
surfaced rather than guessed at.
