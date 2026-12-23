- **`klt signoff --manifest` no longer keeps an item `met` after a tracked
  file joins a glob of its attestation inventory** (#10732): the manifest
  grade re-hashed only the files the envelope's `present` checks recorded, so
  a new git-tracked file matching a `{"glob": ...}` member went unnoticed
  unless `klt signoff --attest N --check` also ran. The grade now re-expands
  the bound inventory's globs from the git index: a tracked match with no
  `present` check is `unmet` with `stale_evidence`, and
  `detail.artifact_binding.members` names the file (`status: "stale"`,
  `reason: "unattested_glob_match"`). An untracked match is still not a
  member. **Behaviour change for glob inventories over a `.git`-less copy:**
  a glob expands from the git index and never from the filesystem, so a
  manifest graded with `--repo-root` over a copy that has no index of its own
  (including a copy inside another git repository) is now `unmet` with
  `unverifiable_provenance` and `reason: "glob_unlistable"` instead of `met`;
  grade it inside its checkout. An envelope that records a glob-capable
  inventory and binds nothing readable as one is `unverifiable_provenance`
  with `reason: "inventory_unreadable"`. Inventories with no glob member and
  hand-written envelopes grade exactly as before, with or without git. The
  new `reason` values and `detail.hint` are additive; no `schema_version`
  change. Documented in [`docs/cli/signoff.md`](docs/cli/signoff.md) "Glob
  members" and "Grading outside a git checkout".
