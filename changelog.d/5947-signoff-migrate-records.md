- **`klt signoff --migrate-records --manifest FILE` converts a block's classic
  `--attest` envelopes to the record format in place** (#5947, additive —
  `schema_version` unchanged; phase 3 of #5945). For every citation whose
  file is a classic `klt signoff --attest` envelope it writes
  `<envelope>.records` beside the envelope, rewrites the envelope as the
  judgment envelope (`kind: "generic-records"`, `record_format: 2`), and
  moves the citation's `content_hash` to the inventory's hash, publishing
  every file together or not at all. No declared command runs: every
  judgment — a command's recorded exit status, a tool or PDK pin, an item-8
  citation or metric check — is carried verbatim, so the converted pair is
  byte-identical to what `--records` would have committed and both gates
  (`--check`, `--manifest`) say the same before and after. Already-converted
  items and non-attestation citations are skipped, so a mixed checkout
  converts item by item and a second run writes nothing. A citation whose
  evidence is stale, failing, malformed or unsupported, whose manifest pin is
  not the envelope's own input hash, whose item 1 declares `recorded`
  freshness (naming the artifact), or whose records destination is refused,
  is left byte-identical and reported while the rest convert (exit `3`).
  So is one whose inventory membership changed, whose cited file cannot be
  read, or whose write would change what another citation reads
  (`conflicting_artifact`).
  Verified out of band on `sg13g2-lna` @ `cc8c93ea`, `sky130-temp-por` @
  `77cc6ec9` and `gf180-gate-driver` @ `ec8ae845`: 103 pins preserved,
  verdicts unchanged. See `docs/cli/signoff.md`, "Migrating classic evidence
  to the record format".
