- **`klt sim --attach <job_id>` and implicit `--resume` no longer return a
  stale pass after a transitive `.include` edit** (issue #8400, 2026-12-02,
  `klt sim` `schema_version` unchanged; adds the receipt's `netlist_closure`,
  `environment.netlist_closure_scope`, and `environment.remote`'s
  `runner_netlist_closure` / `netlist_closure_verified_by`): the single-job
  submit receipt identified a job by its request digest and top-deck digest
  only, so editing only a nested include between `--submit-only` and
  `--attach` collected the job that ran the *submitted* bytes and presented
  them against the *edited* closure (a divider that now failed read as a
  pass, with the edited include's digest beside the old measurements). Both
  unsharded corner-job receipts (the blocking submit's and `--submit-only`'s)
  now record the shared closure key (#8395): an `--attach` whose matching
  receipt carries a different key is refused with `resume_fingerprint_mismatch`
  before any poll, collection or launch, and a `--resume` whose receipt does
  submits afresh and grades the edited deck. Receipts written earlier have no
  key and verify nothing; there the runner's own report decides -- when it
  carries include digests that conflict with the staged inputs the run fails
  with `batch_netlist_digest_mismatch` after one collection, and a legacy
  runner is checked against its top deck as before. A report whose closure is
  only the collecting client's scan says so with
  `netlist_closure_scope: "client-at-collection"`; a fresh single-job submission, a
  matching receipt or a matching runner report yields `"staged"`. A fresh
  sharded, local or SSH run omits the scope for its pre-dispatch scan.
