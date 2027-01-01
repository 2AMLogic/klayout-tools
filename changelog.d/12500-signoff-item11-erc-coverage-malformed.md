- **`klt signoff --manifest` no longer grades T1 item 11 `met` on a malformed
  `erc_coverage` block** (#12500). A `klt erc` report states its antenna
  checks in `coverage` and its connectivity checks in `erc_coverage`, and
  item 11 grades the connectivity checks. The `malformed_coverage` check of
  #5643 read only `coverage`, so a hand-trimmed `erc_coverage.skipped` list or
  `erc_coverage: null` left the item `met`, and a `skipped` or `inapplicable`
  value that was not a list raised `TypeError` instead of producing a report.
  Item 11 now refuses such a report as `unmet` / `malformed_coverage`.
  `detail.cited_evidence` names the ERC report and `detail.coverage_error`
  carries the validator's message behind an `erc_coverage: ` prefix. Reports
  with a malformed `coverage` block, a declared tie missing from
  `erc_coverage.checked` (`tie_coverage_incomplete`) or a failing LVS part
  (`lvs_did_not_pass`) read as before, as do reports whose `erc_coverage`
  validates or that have no `erc_coverage` key.
