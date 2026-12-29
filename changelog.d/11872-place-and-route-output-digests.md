- **`klt place-and-route` reports the digest of its routed database** (#11872,
  additive — `schema_version` unchanged). A run that reaches `route` adds
  `odb_path` and `odb_content_hash` for `<top>_route.odb`, including under
  `--resume`; both are `null` for a run that stops earlier. The value equals
  the `eco.input.content_hash` a later `--eco` run records for the same bytes.
  `--eco` reports add `odb_content_hash` and `def_content_hash` for the files
  they write. `--check --rerun` compares `odb_path` by file name and ignores
  `odb_content_hash`; a report committed by an earlier release has no
  `odb_path` and reports it as drift.
