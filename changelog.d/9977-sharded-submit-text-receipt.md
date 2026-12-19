- **`klt sim --submit-only` on a sharded request no longer crashes in the
  default text format** (issue #9977). The sharded receipt carries `shards[]`
  and `manifest_path` instead of a single `job_id`, and the text renderer read
  `job_id` unconditionally -- so `--format text` (the default) died with
  `KeyError: 'job_id'` after the fleet jobs had already launched, and the
  caller got a traceback instead of the receipt or the shard map path. The
  text receipt now prints one `shard <index>: <job_id>  <job_uri>` line per
  shard, then the `batch-shards.json` path, then the `--attach` command that
  collects the shards. The command repeats the submit-time flags `--attach`
  needs (`--backend`, `--hosts`, `--max-units-per-job`, `--capacity-retries`,
  `--max-workers`, `--budget-s`, `--pdk-root`, `--timeout-s`,
  `--require-pdk-match` and `-o`, each only as it was given): a split chosen
  with `--max-units-per-job` is part of the request digest, so an attach that
  dropped it was refused with `differing request field(s):
  batch.max_units_per_job`. `--wait-for-capacity` and `--max-concurrent-jobs`
  are never repeated (`--attach` refuses the first and does not compare the
  second). The JSON receipt and the unsharded three-line text receipt are
  unchanged.
