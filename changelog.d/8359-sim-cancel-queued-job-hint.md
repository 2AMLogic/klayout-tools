- **`klt sim --cancel` on a queued, never-launched batch job keeps its refusal
  and says the fleet side must cancel it** (#8359, additive —
  `schema_version` unchanged): a job the fleet accepted but had not yet
  provisioned (`--job-status` reads `state: "pending"`) is refused by the
  fleet's cancel verb with `batch_cancel_nothing_to_cancel`, because that verb
  short-circuits before the `status.json` write that would keep the fleet's
  `reconcile` from launching the job later. The refusal adds `error.hint` only
  if `status.json` explicitly reports `pending`, or if S3 confirms that
  `status.json` is missing and `job.json` exists. Other states and inconclusive
  reads keep the plain refusal. Both forms have the same `error.code` and
  exit code. The `--batch-set` `not_launched`
  messages no longer advise cancelling the job: they name `klt sim --job-status
  <id>` and the attach forms (`--attach <id>`, or `--attach <batch-shards.json>`
  for a sharded run). `docs/cli/sim.md` and `docs/json-contract.md` record the
  limitation and the field. Marking a queued job terminal is a fleet-side
  change (2AMLogic/2am `cmd_cancel`) and is not part of this change.
