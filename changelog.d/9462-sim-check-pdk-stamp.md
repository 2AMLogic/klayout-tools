- **`klt sim --check` accepts a PDK-root include on the report's PDK stamp**
  (#9462): an `environment.netlist_closure` entry left to the executing host
  with `unhashed_reason: "pdk_root"` no longer forces `indeterminate` when the
  report records which PDK revision ran — the worker's
  `environment.remote.worker_environment.pdk.stamp_sha256` (every
  `fleet[]` member under sharding), else the submitter's
  `provenance.pdk.version`/`commit`/`install`. Nothing is hashed: the
  `skipped[]` row stays with an additive `accepted_by: "pdk_stamp"` and a
  reason naming the stamp, the additive top-level `pdk_stamp` is
  `{field, value}`, and with every re-hashed entry matching the verdict is
  `status: "match"` / `diagnosis: "intact"` (exit `0`) with a `note` saying
  what it rests on. An `env_var` entry or an unstamped `pdk_root` entry still
  reads `indeterminate`. The same run records `netlist_identity: null`, which
  `--check` used to render as drift (`expected: None, actual: None`); that row
  is now an additive `status: "not_recorded"` (`[NOT RECORDED]` in text) — a
  non-match that no longer contributes to `status: "drifted"` — while a
  recorded `null` with a recomputed identity still does not match.
