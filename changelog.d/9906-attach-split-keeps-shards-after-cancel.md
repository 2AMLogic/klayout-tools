- **`klt sim --attach <shard map>` on a split deck list keeps the shards that
  ran when the fleet cancelled one of their jobs** (issue #9906): the first
  cancelled shard the attach reached raised `batch_job_cancelled` out of the
  whole request -- no report was written, and the decks of the shards that had
  already finished were not reported either, so each finished job had to be
  attached again one by one with a request file holding just its decks. A
  cancelled job is now one failed shard: each of its decks is reported `error`
  with diagnostic code `batch_job_cancelled` naming the job, the shards before
  and after it are collected and merged in request order into one report
  (`status: "error"`, exit code `4`, `environment.remote.shards[]` marking it
  `failed`), written through the normal report path, and nothing is
  re-launched or retried. Under `--collect-partial` a confirmed cancellation is
  terminal rather than `unfinished_shards[]` -- also when the map still records
  the shard as `submitted` because it was cancelled before it launched -- while
  shards that are genuinely unfinished stay listed there and are not waited
  for. Shard-map validation and `--attach <job id>` on a cancelled job (still
  the fail-fast `batch_job_cancelled` error) are unchanged.
