- **`klt sim --attach <job_id>` no longer reports an unverifiable include
  closure as an edit** (issue #8697, 2026-12-03, `klt sim` `schema_version`
  unchanged, no field added or removed; message text only): a receipt whose
  `netlist_closure` holds entries keyed to never match a later run (a
  `$PDK_ROOT/...` or `models.pdk_root` include left to the executing host, or
  an unresolvable closure; see #8400) was refused with "the netlist's include
  closure differs from the submitted one ... supply the original include
  files" -- a cause that was false and a remedy that could not work, since
  every such entry carries a fresh nonce and matches not even an unchanged
  deck. The refusal is unchanged (still `resume_fingerprint_mismatch`, still
  before any poll, collection or launch) and now says `--attach` cannot
  verify the closure on this host, naming each `host_resolved` target with its
  reason and each `unresolved` detail. A receipt holding only verified
  `sha256` entries keeps the edit diagnostic and its restore-the-files remedy.
