- **`klt sim --cancel` on a queued, never-launched batch job keeps its refusal
  and says the fleet side must cancel it** (#8359, additive —
  `schema_version` unchanged): a job the fleet accepted but had not yet
  provisioned (`--job-status` reads `state: "pending"`) is refused by the
  fleet's cancel verb with `batch_cancel_nothing_to_cancel`, because that verb
  short-circuits before the `status.json` write that would keep the fleet's
  `reconcile` from launching the job later. `error.code` and the exit code are
  unchanged; when one follow-up status read sees the job `pending`, the error
  envelope additionally carries `hint` (the job is queued and not cancellable
  from the client; a fleet-side cancel is needed), omitted for every other
  state and whenever that read fails. The `--batch-set` `not_launched`
  messages no longer advise cancelling the job: they name `klt sim --job-status
  <id>` and the attach forms (`--attach <id>`, or `--attach <batch-shards.json>`
  for a sharded run). `docs/cli/sim.md` and `docs/json-contract.md` record the
  limitation and the field. Marking a queued job terminal is a fleet-side
  change (2AMLogic/2am `cmd_cancel`) and is not part of this change.
