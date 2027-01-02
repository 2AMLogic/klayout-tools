- **`klt sim` gives the recovery commands for every unconfirmed shard launch
  of a blocking batch run** (#12626, additive — no `schema_version` bump). A
  blocking run split over several jobs, of corners or of a deck list, whose
  paid launches timed out with nothing to confirm them exited `4` with the jobs
  left `launching` in `batch-shards.json` and no command to inspect or abandon
  them; for corners stderr only suggested `--resume`, which keeps such a job
  and submits nothing in its place. The report now lists each job in
  `environment.remote.unconfirmed_launches` (`{"index", "job_id"}`, shard
  order), and after the report stderr names, once per job, its
  `klt sim <request> --job-status <job>` and `--cancel <job>` commands with the
  request path quoted for a shell. The notice says that the job may still
  start, what `--resume` does before and after a cancel (or the plain
  `--attach`, for a map `--resume` refuses), and that `KLT_BATCH_MAX_LAUNCHES`
  bounds the launch commands of one `klt` process, shared by the shards of a
  request and the members of one `--batch-set`. Nothing is cancelled or
  launched again, a collected sibling is not named, and a timeout the
  inventory or a status confirmed is collected as before with no notice. Exit
  codes, map states, unit diagnostics, the single-job and `--submit-only`
  recovery messages and the `--batch-set` notices are unchanged. See
  `docs/cli/sim.md`, "A blocking sharded run names its unconfirmed jobs".
