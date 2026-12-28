- **`docs/cli/sim.md` states how a `klt sim` deck report's `units[]` row
  relates to the unit's `unit.json` `result`** (#11510). A new section, "A
  unit's report row and its `unit.json`", says the two are the same fields
  with the same values only for a unit run by a runner with the content
  hashes (`0.10.11` and later) and neither resumed nor graded, and that the
  equality is not a contract. It names each case where they differ, with the
  fields: a runner that predates the hashes (the client fills all five with
  `null`; the real digests are in the record's `output_sha256` and
  `key.inputs`/`key.includes`), `--resume` (`resumed`, sometimes
  `unverified_files`, and the five hash fields projected from an older
  record), a failed `--require-pdk-match` check (`status` and an appended
  `pdk_stamp_*` diagnostic; the record is not rewritten), and a failed
  `remote` job whose pulled tree verifies (the job's failure fields beside
  the record's hashes). It tells a caller to compare over the fields the
  record carries, not by whole-object equality. Documentation only; no code,
  report or record shape changes, and `schema_version` stays `4`.
