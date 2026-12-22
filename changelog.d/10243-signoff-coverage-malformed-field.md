- **`klt signoff` refuses a DRC report whose coverage field is not a list
  under `require_coverage_disclosure`** (#10243). A cited `klt drc` report
  whose `coverage` carries `layers_in_stream_without_rules`, `rules_skipped`
  or `deck_scope` as a string, an object, a number or `null` used to compare
  as if it reported an empty list, so a claim that declared nothing graded
  item 3 `met`. Under the ratchet such a report now grades item 3 `unmet` /
  `coverage_undisclosed`, with `detail.coverage_undisclosed.reason:
  "malformed_coverage_field"` and `fields` naming each such field, whatever
  the declaration says; `--format text` names the fields. An absent field
  still compares as the empty set. Under `require_full_coverage_disclosure`
  the same applies to `unmodeled_rules` and `approximated_rules` (#10283).
  With the ratchet off, grading and JSON output are unchanged.
