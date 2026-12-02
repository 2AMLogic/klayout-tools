- **`klt drc --engine klayout`: coverage assertions on a narrowed GF180 selection
  require measured deck starts** (#8338). With `--deck-var decks=all,-<tag>`, a
  matching `--expect-rule-categories[-file]` assertion now counts as satisfied
  only when the omitted decks are known and every selected deck started. The
  run then reports `clean_partial`, and `coverage_assertion.omitted_decks` names
  the excluded decks. An unmeasured or partly started selection records
  `satisfied: false` with `unsatisfied_reason: "unmeasured_deck_selection"` and
  stays `coverage_unknown`. A count or set mismatch still fails with exit 1.
  The docs require a fault-fixture control run on the same selection.
