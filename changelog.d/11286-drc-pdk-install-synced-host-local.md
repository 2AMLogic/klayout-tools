- **`provenance.pdk.install.synced` is documented as host-local** (issue
  #11286, documentation only — no field is added, removed or renamed, and no
  `schema_version` bump). Two hosts that resolved the same pinned PDK
  (`install.sha256`, `install.version`) with the same KLayout binary produced
  `klt drc --engine klayout` reports that were byte-identical except for
  `provenance.pdk.install.synced`, the local PDK store's own sync or install
  timestamp, so a consumer that re-ran a deck and byte-compared against a
  committed report failed on that one value alone — on an unchanged stream,
  deck and verdict. `docs/schemas/drc-response.schema.json` now documents
  `provenance.pdk.install` and its `synced` (a string or `null`; the object
  stays optional and `null`-able, so every existing report still validates and
  the raw report shape is unchanged), and `docs/json-contract.md` states that
  the value differs across hosts at one pinned PDK and never stabilises on a
  given host pair. No behaviour changes: `klt drc --check REPORT --rerun` and
  `klt evidence canonicalize --kind drc REPORT` already excluded the whole
  `install` object (issue #8007), and the contract now points consumers who
  compare regenerated reports at that canonical view instead of a byte
  comparison of raw reports.
