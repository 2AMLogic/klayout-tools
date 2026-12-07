- **Added** (#9257, `klt signoff` T1 item 6 `not_applicable` markdown spec;
  additive — **no** `schema_version` bump, no new reason string, no manifest
  schema or CLI change): a `markdown-table` spec with no `Status: <value>`
  line is `ratified` through a header line `Ratified by [decision record
  N](<path>)` when the relative link resolves from the spec's directory to
  a file inside the repository. This lets existing specs keep their recorded
  hashes. An invalid or missing record gives `invalid_evidence` naming the path.
  An explicit `Status: ratified` also satisfies the check. A different status
  paired with a decision-record declaration gives `invalid_evidence`.
