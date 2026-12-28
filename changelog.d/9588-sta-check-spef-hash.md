- **`klt sta --check` now re-hashes the request's SPEF** (#9588, 2026-12-09):
  cheap mode compared only the geometry source and each Liberty, so editing the
  one input a SPEF-annotated report exists to pin still read `match` while
  `--rerun` (not the cheap check) was the only thing that could notice. The
  request's `spef` is now resolved as a run resolves it and re-hashed against
  the report's recorded `spef_content_hash`: a scalar `spef` adds one top-level
  `spef_content_hash` entry to `checks[]` (even when several Liberty corners
  share it), a map-form `spef` adds one
  `corners[<corner>,<axis>].spef_content_hash` entry per cell, labelled like the
  existing `deck.content_hash` entries. A changed SPEF gives `status: drifted`
  (exit 3) naming only the affected field; an unchanged one still gives `match`
  with no OpenROAD run. A `null` or absent recorded digest against a request
  that has a `spef` never matches, so a SPEF report written before the field
  existed now reads `drifted` until regenerated — deliberate, per the "nothing
  recorded is not a pass" rule. A request with no `spef` adds no entry. The new
  entries follow the existing ones, so earlier `checks[]` positions are
  unchanged; additive only, no `schema_version` bump. Documented in
  [`docs/cli/sta.md`](docs/cli/sta.md)'s "`--check` / `--rerun`" section.
