- **`klt sim --backend batch` warns when a job that selected `on-demand`
  capacity was observed on Spot** (#10282; additive -- one report-level
  `diagnostics[]` entry and one `klt sim: warning:` line per report, no
  `schema_version` bump). A report echoes the purchase model a job was
  selected for (`environment.remote.capacity`, issue #10198) beside what its
  `status.json` observed (`lifecycle`, `spot`), and until now nothing
  compared the two: a run that asked for on-demand capacity and ran on Spot
  -- the fleet launcher defaults to Spot when it cannot read `capacity` from
  the job's `job.json`, and a fleet older than the key ignores it -- was
  reported without a warning. Every collected corner and deck-list report
  now carries one `batch_capacity_not_honoured` entry (`severity:
  "warning"`) whose `jobs[]` names each affected job with its `job_id`, its
  `index` in `fleet[]` / `shards[]` and the observed `lifecycle` / `spot`;
  under sharding the entry is built from every shard's own report, so a Spot
  run on a later shard is still named. `status`, the exit code and the JSON
  fields are unchanged; Spot/Spot, on-demand/on-demand and a status that
  publishes neither field emit nothing. `commands[]` reports have no
  report-level `diagnostics[]` and are unchanged.
