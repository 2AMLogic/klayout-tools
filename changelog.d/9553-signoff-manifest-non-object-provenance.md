- **`klt signoff --manifest` grades a cited envelope whose `provenance` is not an object as
  `unmet`/`unrecognized_envelope` instead of crashing** (#9553, 2026-12-09). A cited `klt drc`,
  `klt lvs` or any other recognised envelope whose `provenance` was a non-empty string, array,
  number or boolean (hand-edited or truncated evidence), or whose `provenance.input` was,
  raised `AttributeError: '<type>' object has no attribute 'get'` from the grader: exit `1`,
  nothing on stdout and a traceback on stderr, under `--format json` and `--format text`
  alike. The block is now shape-checked where the grader first reads it, so the citing item
  grades `unmet` with `reason: "unrecognized_envelope"` and the full report still prints
  (exit `3`) -- the refusal a truncated envelope already got -- for a file-backed and a
  command-backed citation alike; an `error` envelope carrying such a block is refused the same
  way rather than graded `check_errored`. An absent or `null` `provenance`, and an absent or
  `null` `provenance.input`, still read as empty and grade exactly as before. An evidence file
  that already carries a non-object block, and was tolerating it, now has its citation
  refused: an empty one (`""`, `[]`, `0`, `false`) used to read as *no* provenance at all (a
  pinned citation: `unverifiable_provenance`); repair the block or cite another artifact. No
  JSON field is added or renamed and `schema_version` is unchanged; envelope-aggregation mode
  (`klt signoff drc.json`) is unchanged. Retires the workaround of validating an evidence
  file's shape before citing it.
