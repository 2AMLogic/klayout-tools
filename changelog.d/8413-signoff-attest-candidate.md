- **`klt signoff --attest`: a command check that audits the committed baseline can take the
  candidate envelope** (#8413). A `command` in an attestation inventory (item 9 `cold_start`,
  item 10 `checks[]`, item 1 `derived[].check`, item 8 `envelope_checks`; item 2 refuses it)
  may declare `"takes_candidate": true` (boolean, default `false`; anything else is refused,
  exit `1`). `--attest` then mints in two passes: the unflagged commands run first and the
  envelope they produce -- with each flagged check standing in as passed -- is the
  **candidate**, written to a run-scoped scratch file outside the repository whose absolute
  path each flagged command reads as `$KLT_ATTEST_CANDIDATE`. The flagged commands run
  once each and gate exactly as before; the envelope is then re-assembled, re-measuring
  every inventoried file, the input binding and the pins *after* they ran, and compared byte
  for byte with the candidate. A flagged command that passed while its own run moved the
  envelope it audited is re-emitted with `exit_status: 0`, `passed: false` and the new
  `error` value `"candidate_mismatch"`, so `status` is `fail` (exit `3`, nothing written).
  A pass is only ever minted when the audit saw exactly the envelope that gets written,
  which gives re-attesting after an inventoried file changed a supported order of
  operations instead of a hand-predicted envelope. The flag is echoed on the emitted
  `attestation.checks[]` entry as `"takes_candidate": true` (part of `--check` drift, and
  taken from the current inventory on a carried `local_only` check); an unflagged command
  never sees the variable; the scratch file is removed on success, failure and timeout and
  its path never enters the envelope. Execution order moves (flagged commands run after
  every unflagged one); declaration order inside the envelope does not. Additive, no
  `schema_version` bump: an inventory without the flag mints the bytes it always did.
