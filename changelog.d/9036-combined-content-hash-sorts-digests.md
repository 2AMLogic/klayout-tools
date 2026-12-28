- **Multi-source `provenance.input.content_hash` no longer depends on where
  the source files live** (#9036; the field's shape is unchanged and its
  value is not, so there is no `schema_version` bump — the change is
  disclosed here instead): the combined digest that `klt synthesize`, `klt
  equiv`, `klt formal` and `klt functional-verification` record for a
  request with more than one source sorted the *absolute paths* and
  concatenated the per-file digests in that order, so it was independent of
  the order of the list but not of the location of the files. Once the
  sources span two roots (a PDK install's models resolved through
  `request.pdk` next to a project netlist), the lexicographic order of those
  roots' paths decided the digest: the same bytes checked out at a different
  absolute path produced a different `content_hash`, and because the verb's
  own `--check` re-derives the field it reported that one entry as drift.
  The per-file digests are now sorted instead of the paths — the combination
  order is a function of the content alone — so the same contents hash
  identically from any checkout. **Multi-source digests change once**: a
  source set whose per-file digests were not already concatenated in sorted
  order (roughly half of two-file sets) records a new `content_hash`. A
  report recorded by an earlier version for such a set no longer matches
  under `--check` and needs regenerating (cheap-mode `klt synthesize
  --check` still accepts the earlier digest, #9738); a `klt signoff`
  manifest that pinned the old value needs re-pinning (it grades
  `stale_evidence` against a regenerated report); an on-disk `klt equiv`
  stage record for a request with such a set on its gold or gate side is
  discarded with the existing `resume_stage_record_discarded` diagnostic.
  Single-source `content_hash`, and every set whose digests already sorted
  in path order, is unchanged.
