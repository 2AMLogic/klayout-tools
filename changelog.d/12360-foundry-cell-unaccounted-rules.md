- **`klt signoff` says which rules a lapsed foundry-cell exception left
  unaccounted for** (#12360, additive — `schema_version` unchanged). Beside
  `violation_outside_excepted_cell`, item 3's
  `detail.foundry_cell_exceptions` now carries `unaccounted_rule_counts`: per
  rule, the block markers neither attributed to an excepted cell nor matched to
  a bare-cell marker. The key is omitted when the count could not be complete,
  and becomes `unaccounted_rule_count` under `redact_coverage_names`. Verdicts,
  reasons and lapse tokens are unchanged, and a committed tier report rendered
  before the key existed still reads `match` under `klt signoff --check`.
