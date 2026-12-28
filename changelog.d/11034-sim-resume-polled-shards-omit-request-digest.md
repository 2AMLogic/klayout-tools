- **`klt sim --resume` leaves `request_sha256` out of `batch-complete.json`
  when the corners it collected came from still-running shards of a blocking
  run** (#11034). The resume harvest collects what is terminal and leaves a
  running shard to the dispatch, which re-attaches to its recorded job
  (#10613). A blocking run's `batch-shards.json` names no request, so
  nothing ties the corners polled that way to the resuming request, but the
  completion record wrote the resuming request's digest: the checkpoint
  carried it from the open, and the harvest cleared it only when it had
  collected something. A request edited in a field the fingerprint leaves
  out (`options.retry_on_convergence_error`) then collected the earlier
  request's jobs, and the record it wrote named the edited one, so the next
  `--resume` of the request that actually ran the corners was refused with
  `resume_fingerprint_mismatch` (`request_sha256`). The digest is now left
  out whenever a retained map names no request, whether its shards were
  harvested or polled, before or after a resume that gave up polling; such a
  record replays on the fingerprint, `units_sha256` and `netlist_sha256`
  alone, for either request. A `--submit-only` map's polled jobs still
  record their digest, and a run with no retained map still names its own
  request.
