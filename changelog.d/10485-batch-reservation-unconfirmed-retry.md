- **`klt sim --backend batch` launches the same job again after the fleet
  refuses an unconfirmed launch reservation, and replays a timed-out
  credential lookup on read-only steps** (#10485; additive -- a new `sim`
  error code `batch_reservation_unconfirmed`, no `schema_version` bump).
  Inside `batch.capacity_wait_s` / `--wait-for-capacity` the refused job id
  is launched again, at most 3 more times per launch and never past the
  budget; nothing is uploaded again, and a sharded run neither spends a
  `--capacity-retries` pass on it nor submits a replacement job. Only the
  launcher's own refusal counts (exit status `1` and its `error: cannot
  confirm this launch's ... refusing to launch` line): the same words as a
  warning, inside another error, or beside a signal or another exit status
  are not launched again. A credential failure during the paid launch is
  still never replayed. The read-only launch report and `--job-status` replay
  a transient credential lookup after 1 s and 2 s, and every launch, sharded
  or not, gives its child processes `AWS_METADATA_SERVICE_TIMEOUT=10` and
  `AWS_METADATA_SERVICE_NUM_ATTEMPTS=10` unless the caller set them. See
  `docs/cli/sim.md`, "Capacity refusal and `batch_no_capacity`".
