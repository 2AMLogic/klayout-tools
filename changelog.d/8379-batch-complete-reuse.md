- **`klt sim --resume` re-reports a finished sharded `batch` run instead of
  re-submitting it** (issue #8379, 2026-11-30, behavior fix — `klt sim`
  `schema_version` unchanged, no JSON field added): a sharded run that finishes
  with no unrun unit now writes `<artifacts-dir>/batch-complete.json` (fingerprint,
  per-unit id/sample/seed digest, final corner reports) before removing its shard
  map. A later `--resume` with the same `-o` (including every member of a
  `--batch-set --resume` pass) rebuilds the report locally with nothing
  submitted and no remote read; a record for another request, another Monte
  Carlo seed, or a changed resolved netlist (including a transitive
  `.include`) is refused with `resume_fingerprint_mismatch`, as is one whose
  netlist or `.include` closure cannot be resolved or fully hashed now (an
  include only the executing host holds, recorded with `sha256: null`, is
  never reused on an identity that cannot see an edit to it); a run without
  `--resume` discards it before dispatching.
