- **Added** (#9257, `klt signoff` T1 item 6 `not_applicable` markdown spec;
  additive — **no** `schema_version` bump, no new reason string, no manifest
  schema or CLI change): a `markdown-table` spec with no `Status: <value>`
  line is `ratified` through a header line `Ratified by [decision record
  N](<path>)` when the linked record exists, with the path resolved relative
  to the spec file. Adding a `Status:` line to an already-ratified spec
  changes its hash and needs a new decision record in every repo that carries
  it, so a fleet recording ratification only through the decision record was
  refused with `invalid_evidence` (`no 'Status: <value>' line found`). A link
  to a missing record is `invalid_evidence` naming the path. `Status:
  <value>` is unchanged; with both lines present the `Status:` line stands
  unless its value is not `ratified`, in which case the two disagree and the
  item is `invalid_evidence`.
