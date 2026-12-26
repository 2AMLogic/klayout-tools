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
  being no part of the request fingerprint, and `--attach` of a shard map
  ignores the cap. `klt pex --submit-only --max-concurrent-jobs N` passes the
  cap to each leg, so a leg that splits into more than `N` shards now fails
  that submit. A corner retry over an existing shard map also refuses, before any upload or
  launch, when no recorded request digest matches (a blocking run's map now
  records `dispatch_request_sha256`; a `--resume` or `--attach` drops it), or
  when the resolved jobs prefix, region, profile or bucket differs from the
  one the jobs were submitted to; maps now record the bucket as
  `bucket_sha256`.
