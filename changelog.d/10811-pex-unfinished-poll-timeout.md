- **`klt pex` lists a sim leg whose batch job may still be running in
  `unfinished[]`** (#10811). A leg whose shard was still running at the poll
  timeout (`batch_poll_timeout`) or stuck after a Spot interruption
  (`batch_job_interrupted`) returns error corners instead of raising, and
  `unfinished[]` used to omit it: a schematic or extracted corner showed only
  as an `error` `delta[]` row and a device-only one only as
  `device_only_status: "error"`, so the field did not say that the job could
  still be collected. The schematic, extracted or device-only leg now
  contributes one `{testbench, side, corner_ids, unfinished_shards,
  resumable, shard_map}` entry naming exactly the affected corners, in a
  blocking and an `--attach` run alike. A leg whose only failures are
  `batch_job_failed` or `batch_job_timeout` gets no entry; `status`, the
  `delta[]` rows and the exit codes are unchanged. A sharded leg's entry
  carries `resumable: true` and its `shard_map`; a single-job leg reports
  neither (`resumable: false`, `shard_map: null`), which does not mean the
  work is lost — its job id is in
  `testbenches[].sides.<side>.environment.remote.job_id`. Continue an
  `--attach` run by re-running the same `--attach` until `unfinished[]` is
  empty (`--resume` is refused with `--attach`), and a blocking run with
  `--resume`. See `docs/cli/pex.md`, "Recovery" under `--hosts`, `--resume`.
