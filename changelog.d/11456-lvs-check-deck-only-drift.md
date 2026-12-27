- **`klt lvs --check` names curated-deck drift alone** (#11456).
  Cheap mode adds `"deck_only_drift": true` when one or more checks fail and
  every failed check compares two valid, different curated-deck hashes
  (`provenance.deck.content_hash` or `provenance.extraction_deck.content_hash`).
  The result retains `status: "drifted"`, exit `3`, and each row's
  `expected` and `actual` values. The flag covers the checks that ran and is
  reserved for reports using curated decks. Text output also names the drift.
  To verify the verdict under the installed deck for a pre-extracted
  layout, run `klt extract` on the source layout and compare the new
  netlist. The LVS guide also explains how to reproduce an unreleased
  producing build with `provenance.klt_reinstall_spec`, or find a release
  for a deck hash with `klt deck resolve`.
