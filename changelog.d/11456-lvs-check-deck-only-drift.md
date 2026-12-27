- **`klt lvs --check` names curated-deck drift alone** (#11456; additive —
  `schema_version` unchanged). A committed report whose layout, reference and
  every other input re-hash as recorded, but whose curated deck hash
  (`provenance.deck.content_hash` and/or
  `provenance.extraction_deck.content_hash`) differs from the one this
  install derives, read exactly like a changed layout: `status: "drifted"`,
  exit `3`, and only the field names in `checks[]` to tell them apart. The
  cheap-mode result now also carries `"deck_only_drift": true` when the deck
  rows are the only checks with `match: false` and each is a known hash that
  moved. Nothing else changes: `status` stays `drifted`, the exit code stays
  `3`, and the deck row keeps `expected`/`actual` — the key classifies the
  drift and does not clear it, nor say the verdict holds under the new deck
  (`--check --rerun` re-compares). The key is absent when any other check
  drifted or is unverifiable, when a deck row has no baseline or no installed
  hash, and from every `klayout-runset` report (its
  `provenance.runset.content_hash` is an input row); `--format text` prints
  the same finding as one `note:` line. `docs/cli/lvs.md` now also names
  `provenance.klt_reinstall_spec` as the way to re-obtain an unreleased
  producing build, beside `klt deck resolve` for a released deck hash. See
  `docs/cli/lvs.md` ("`--check` / `--rerun`", "A verdict that flipped after
  a toolchain bump").
