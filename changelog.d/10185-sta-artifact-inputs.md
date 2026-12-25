- **`klt sta` requests can name `def`, `verilog` and `spef` by `artifact:<key>`
  URI** (#10185; additive -- a new accepted value for three existing request
  fields, no new flag or field, `schema_version` stays `2`). A request could
  name these inputs only by path, so a repo that commits an artifact-store
  manifest instead of the bytes had to commit a request pointing at wherever
  someone staged the file by hand. The string form of each field, and each
  `min`/`nom`/`max` value of a map-form `spef` (mixed freely with paths), now
  also takes a manifest entry's `uri` verbatim. `klt sta` fetches the object
  through `$KLT_ARTIFACT_BROKER` -- the same manifest-free route as
  `klt artifact get "artifact:<key>"` -- and writes the local copy only once
  its sha256 matches the digest in the key, before OpenROAD starts. The copy
  is kept in the scratch directory as
  `.klt/sta/artifact-inputs/<sha256>.<def|v|spef>` and fetched again on every
  run. The report identifies such an input as
  `{"path": "artifact:<key>", "scope": "repo"}` in `def_path` / `verilog_path`
  / `spef_path` (and each `corners[].spef_path`), never by the scratch path,
  and `provenance.input.content_hash` / `spef_content_hash` are that digest.
  A value starting with `artifact:` is never read as a file name: when
  verified bytes cannot be had, the run exits `1` naming the request field
  and the artifact client's error code (`broker_unconfigured`,
  `broker_refused`, `hash_mismatch`, `invalid_manifest`, ...). `--check` and
  `--check --rerun` resolve these inputs the same way; a plain `--check`
  hashes them from a temporary directory and keeps nothing. A request with no
  `artifact:` value is unchanged and never consults the broker. See
  `docs/cli/sta.md`, "Inputs from the artifact store".
