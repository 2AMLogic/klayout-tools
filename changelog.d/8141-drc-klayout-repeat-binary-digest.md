- **`klt drc --engine klayout` records the KLayout binary's SHA-256 and gains
  `--repeat N`** (#8141): a marker count from the native engine is treated as
  a function of input, deck and KLayout version, and is not one -- two
  official KLayout 0.30.12 builds that print the same `-v` returned 0 and 3
  markers on byte-identical input, and one of them alternated between
  repeated runs of a larger deck. Every `--engine klayout` report now carries
  `environment.klayout_binary_sha256`, the bare-hex SHA-256 of the file
  `environment.klayout_binary` names (`null` when it is not a readable file,
  never a failure), so two builds of one version can be told apart where
  `provenance.klayout_version` cannot. The new opt-in `--repeat N` (request
  field `repeat`, 1-50) runs the deck N times, each in a fresh KLayout
  subprocess, and adds a top-level `repeat` block: `requested`, `stable`
  (exactly one distinct marker set), `distinct_marker_sets`, and each run's
  `violation_count` and `marker_set_sha256` (SHA-256 of the canonical JSON of
  that run's serialized `rule_counts` and `violations`). The rest of the
  envelope -- `status`, `violations`, the exit code -- is run 1's unchanged;
  an unstable set also warns on stderr. `--repeat` is refused with an
  application error for `--engine curated`/`both` and for an out-of-range or
  non-integer N, identically for the flag and the request document.
  `--check --rerun` excludes both new fields, so a report committed before
  this change still re-runs as `match`. Additive; no `schema_version` bump.
  The engine-side cause is not diagnosed and not yet reported upstream; see
  `docs/cli/drc.md`'s "Reproducibility" section.
