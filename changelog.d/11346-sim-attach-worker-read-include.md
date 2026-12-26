- **`klt sim --attach <job_id>` collects a deck that includes a file only
  the worker reads** (#11346). The submit receipt keys each such `.include`
  (a `$PDK_ROOT/<rel>` target, or a path under the forwarded
  `models.pdk_root`) under a fresh nonce, so it matched no later run and
  `--attach` after `--submit-only` refused an unchanged deck with
  `resume_fingerprint_mismatch`; the only way to the finished job's results
  skipped the receipt check. `--attach` now compares the closure without
  those nonces: when the request, the top deck, the staged includes and the
  worker-read targets are the same, it collects the job through its receipt
  with no new launch, and the report names what it could not verify under
  `environment.remote.netlist_closure_unverified` (one `{target,
  unhashed_reason}` per worker-read entry). `netlist_closure_verified_by` is
  `"worker"` or absent on such a report, never `"receipt"`. A changed
  request, deck or staged include, another number or set of worker-read
  targets, and a receipt with an `unresolved` closure are still refused.
  `--resume` is unchanged (#10652). See `docs/cli/sim.md`,
  "`environment.netlist_closure_scope`".
