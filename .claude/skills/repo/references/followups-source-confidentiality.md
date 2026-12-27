# `/repo:followups` Reference — Source-repo confidentiality (step 3c)

Moved verbatim from `commands/repo/followups.md` (step 3c). Read this before running that step.

3b resolves how public each *target* is. This step checks the other side of
the same crossing: whether the *source* — the repo this session is running
in — has declared itself confidential or pre-disclosure. A repo can say so in
its own root `CLAUDE.md`, `AGENTS.md` or `GEMINI.md` with language like
"confidential", "do not disclose", "private", "before a provisional is
filed", or "pre-disclosure" —
a firewall rule on outward writes in general, `/repo:followups` included. In
one real run the source repo's `CLAUDE.md` opened with exactly that kind of
line, and nothing in the flow surfaced the mismatch before filing. The same
sentence in an `AGENTS.md` or `GEMINI.md` is the same declaration: a repo that
carries several agent instruction files states its policy in each of them, and
scanning only the Claude Code one would miss a repo that states it in the
others alone.

**Runs once per session, not once per candidate.** Read the root instruction
files — this repo's root `CLAUDE.md`, plus `AGENTS.md` and `GEMINI.md` —
wherever present, and scan each case-insensitively for any of:

- "confidential"
- "do not disclose"
- "private" (the disclosure sense, in instruction-file prose — distinct from a
  `Vis` value of `private` on a target, which 3b already handles)
- "before a provisional is filed"
- "pre-disclosure"

Also honor a structured opt-in in `.repo/scrub.toml` — the same per-repo
config file [[scrub]] already reads for its affiliated-entity allowlist (see
[[scrub]]'s "Allowlist and configuration") — if this repo sets a
confidentiality flag there (e.g. `source_confidential = true`), treat that as
authoritative and skip the keyword scan; a deliberate flag is a more reliable
signal than prose matching and should not need re-confirming every session.

`.repo/scrub.toml` also accepts a third, stricter value: the **string**
`source_confidential = "block"` (distinct from the boolean `true` above).
Where the boolean only strengthens step 4's warning, `"block"` changes step
4's default disposition for `public`/`unknown` rows — see step 4 below. This
is a separate, deliberate opt-in, not a stronger keyword match: the
instruction-file
keyword scan above never sets block mode on its own, no matter how many
confidentiality phrases it matches, because — as the next paragraph explains —
a keyword scan cannot tell a real firewall statement apart from an unrelated
use of the same word, which is a poor basis for something that changes what
gets filed rather than just what gets printed. Only an explicit
`.repo/scrub.toml` opt-in can select block mode. The default (no
`source_confidential` key) and the boolean `true` case are unaffected by this
paragraph and keep today's warn-only behavior exactly as described below.

**When in doubt, warn** — this follows the same fail-closed convention step 3b
already uses for an unresolved target visibility. A match on any phrase above
sets `source-looks-confidential = true` regardless of the surrounding context
— this step does not try to tell a real firewall statement apart from an
unrelated use of the same word. A false positive costs one extra line in step
4's preamble; a false negative is the exact leak this step exists to catch.
The one case that does **not** set the flag is a **missing** `CLAUDE.md` when
`AGENTS.md` and `GEMINI.md` are missing too — no file means no signal to
read, not a signal to assume one way or the other. Check every file that
exists.

This step reads no candidate bodies and re-derives no target visibility — it
produces exactly one repo-wide boolean (`source-looks-confidential`), plus a
second, independent repo-wide flag (`source-block-mode`, set only by the
`.repo/scrub.toml` `"block"` string above and never by the keyword scan), that
step 4 combines with 3b's already-resolved `Vis` column.
