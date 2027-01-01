- **T1 item 2 says when a layout kept in the artifact store counts as
  committed** (#12438, `docs/design-evidence-tiers.md`; checklist wording
  only — no grader, attestation or JSON field change). For an analog
  layout, a routed digital layout and a full-custom digital layout alike,
  "committed" is a git-tracked stream, as before, or an entry of a
  git-tracked artifact manifest with evidence that a store-backed `klt
  artifact verify MANIFEST` run (one without `--local`) reported `ok` for
  that same entry and SHA-256. The manifest alone, schema validation, any
  `--local` pass, a matching regenerated file and a copy published
  elsewhere do not count. Reproducibility of a stored stream stays a
  separate, offline comparison of the regenerated file's SHA-256 with the
  manifest entry. Item 2 still parses into its Analog and Digital columns.
  The rule is carried as two shared notes, so the item 2 rows of a `klt
  signoff --manifest` report gain `notes` and `source_doc_content_hash`
  changes; item verdicts do not. `klt signoff` reads no store-verification
  result, so that evidence is claimant-supplied and reviewer-checked
  (#12439 tracks tool support).
