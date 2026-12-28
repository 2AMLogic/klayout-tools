- **`klt sim --submit-only` refuses a corner split whose shard count exceeds
  the effective `batch.max_concurrent_jobs` / `--max-concurrent-jobs`**
  (#11253; behavior change -- a submit that launched every shard and
  silently ignored the cap now exits `1`). The deck-list split submit already
  refused this combination with `submit_only_concurrency_cap`; the corner
  path (`--hosts N`, `--max-units-per-job` / `batch.max_units_per_job`, or
  `job_ceiling_check: "split"`) launched every shard back to back. A
  submit-only client launches every eligible job before it exits and
  collects nothing, so it could never start a queued shard later. The refusal
  now runs before any S3 write, launch or shard-map creation and names the
  shard count, the cap and the remedies (raise the cap to at least the shard
  count, unset it, or run without `--submit-only`). The request field and the
  flag are each the effective cap, and the flag wins. An unset cap, one at or
  above the shard count, and a one-job request submit as before. A re-run over
  an existing shard map is held to the same minimum on its full shard count
  and leaves the map untouched; raising the cap then resumes it, the cap
  being no part of the request fingerprint. A corner shard-map `--attach`
  accepts a cap below the shard count and applies it to concurrent collection.
  `klt pex --submit-only --max-concurrent-jobs N` passes the
  cap to each leg, so a leg that splits into more than `N` shards now fails
  that submit. A corner submit-only retry also requires a matching request
  digest, or one that differs only in `batch` settings. A blocking run records `dispatch_request_sha256` so a retry can
  recover its job IDs after an attach or a resume with the same settings.
  When model staging is enabled, a retry also verifies the original staged
  inputs for each recorded job before submitting or launching any job; while
  any job of the plan exists, a digest recorded for a shard that never uploaded
  binds too, and one without a digest is staged like a new one. All shards are
  read twice when some still need uploading, so one receipt never combines
  revisions of an input. A retry refuses, with `batch_job_ceiling_exceeded`, to
  launch an already-uploaded job whose `timeout_seconds` exceeds the bound the
  retry assesses. A retry that changes `batch` settings also refuses when an
  uploaded job's `job.json` (capacity, image profile, runner version check,
  launch limit or job bound) differs from what it would upload. A failed
  `job.json` read is retried for transient credential failures and keeps its
  own error code. A never-launched job whose `job.json` is not a JSON object is
  uploaded again under its recorded job ID. Each shard map row keeps the identity its worker was given,
  so attach (by shard map or job ID) and resume recover completed corners after
  a job timeout even when a retry changed how the request is dispatched. A
  submit-only split that cannot publish its initial shard map launches nothing
  and returns no receipt.
  Submit, attach and resume verify the jobs prefix, region, profile and
  bucket before using recorded jobs. The map stores the bucket as
  `bucket_sha256`.
  A refused `--submit-only` leaves the finished run's `batch-complete.json` in
  place, so the next `--resume` still submits nothing. A corner split prepares
  and verifies all local upload copies before publishing its map or dropping
  the record. A shard map whose recorded
  job ID is not a non-empty string of `[A-Za-z0-9._-]`, or that repeats a
  shard index or job ID, is refused as unreadable, before anything is collected
  or launched or the map rewritten.
  A corner submit-only split launches no job whose `launching` state could not
  be written to the map, and a retry checks the fleet inventory and
  `status.json` before launching or re-uploading a job the map calls
  unlaunched. It launches nothing when they cannot rule out an earlier launch,
  so repeating a submit needs a readable fleet inventory, even after a run that
  stopped before starting its launcher. A corner submit from a saved
  one-job shard map refuses `--submit-token`. A one-job submit drops the
  finished run's `batch-complete.json` only after its submit record is written.
