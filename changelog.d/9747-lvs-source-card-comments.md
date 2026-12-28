- **`klt lvs` no longer crashes on a full-line `$` comment in a reference that sets `reference.source_cards`** (#9747).
  With `reference.source_cards` given, the reference pre-pass read every
  non-directive line as an element card and indexed the first token of each.
  A standalone `$` comment line tokenizes to nothing, so the filter raised an
  uncaught `IndexError` before any report existed -- no JSON envelope, and not
  the documented request-error exit -- on either engine that takes the policy
  (`klayout`, `klayout-runset`). A full-line `$` or `;` comment is now left
  in the reference text the reader is handed and nothing is recorded for it;
  the selected cards are still removed and disclosed once each, at their
  original lines. A request without `reference.source_cards` never ran the
  filter and is unchanged.
