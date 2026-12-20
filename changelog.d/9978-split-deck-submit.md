- **`klt sim --submit-only` submits a deck list that `--max-units-per-job`
  splits, and a fresh client collects it with `--attach`** (issue #9978).
  `--submit-only` refused a split deck list with
  `batch_decks_split_unsupported` (issue #5378), so the blocking client had
  to stay alive for the whole run -- three waves of 90-minute jobs, in the
  run that reported it. It now stages and validates every slice, writes the
  shard map the blocking run writes (`batch-shards.json` under the deck
  output directory, `-o` or `.klt/sim` beside the request: the request
  digest, the job location, `deck_slices[]`, and one job id and
  `units_sha256` per slice), launches one job per slice and returns the
  corner path's sharded receipt: `status: "submitted"`, `sharded: true`,
  `shards[]` (`index`, `job_id`, `job_uri`, `unit_start`, `unit_count` over
  the request's deck order) and `manifest_path`, with `job_ceiling` the
  assessment of the slice whose time bound is the greatest. Nothing is
  polled or downloaded. The `--format text` receipt prints each slice, the
  map and the `--attach` command (issue #9977). `klt sim <request> --attach
  <manifest_path>` then collects the merged deck report in request order
  from a new process: repeat `--max-units-per-job`, as for a blocking run's
  map, while `--wait-for-capacity` and `--max-concurrent-jobs` stay out.
  The request-identity check and `--collect-partial` behave as for a
  blocking run's map; a slice the fleet never launched is reported
  `unlaunched`. Before the first upload, the submit can return
  `submit_only_concurrency_cap` when the effective
  `batch.max_concurrent_jobs` / `--max-concurrent-jobs` is below the slice
  count (a submit-only client launches every job before it exits, so it
  could never start a queued slice; an unset cap, or one at least as high,
  submits every slice at once);
  `batch_shard_manifest_report_out` when `--report-out` resolves to the map
  (the submitted receipt would have replaced the only map `--attach` can
  read); `batch_shard_manifest_exists` when the output directory already
  holds a `batch-shards.json`, which is left untouched (resuming a partially
  launched map is issue #9979); and `batch_shard_manifest_unwritable` when
  the map cannot be written, in which case nothing is uploaded or launched.
  It also returns `batch_deck_directory_collision` before upload when the
  map, receipt, or implicit `report.json` would occupy a deck directory.
  Each worker writes `report.json`, so that deck ID is reserved for split submits.
  The split submit holds the output-directory lock through its final map
  write; a competing run receives `outdir_locked`.
  A slice the profile refuses for capacity waits out its budget with the
  "waiting for capacity" lines (issue #9976), and a wait that ends
  unlaunched fails the submit with the refusal's own code, naming the slice
  and the map, which is kept with that slice `submitted`.
  **Removed diagnostic code:** `batch_decks_split_unsupported` is no longer
  emitted. An unsplit deck `--submit-only`, a sharded corner
  `--submit-only` and the blocking split run are unchanged, and shard maps
  and receipts written by every other path keep their warning-only write.
