- **`klt erc` `ties[]` gains `anchor`** (#9067): a caller assertion that the
  `stackup` conductor named by `role` inside `box` *is* the tie's `net`, so
  a well class biased at a net no stream label names is graded instead of
  reporting `erc.missing_tie` on every well whether or not it is strapped.
  The anchor takes precedence over labels for its tie only, is graded
  `erc_coverage.checked_by_assertion`, and leaves the stream untouched, so
  the report stays bound to the unmodified file. A box on no conductor of
  the role, or on conductors of more than one net, is a spec error, never a
  pass. A spec that declares none is byte-identical. Additive; no
  `schema_version` bump.
