- **`klt sim --attach` collects results even after the fleet image changes**
  (#11251). Corner grids and deck lists collected by job id or shard map
  skip the published runner checks. The job's own runner identity supplies
  the runner version (compared with the collecting client's) and feature
  diagnostics, and the post-run `engine_version` check still grades the
  collected report.
  A plain corner-grid shard-map attach can also recover a submitted shard
  that never launched. Once the client confirms the shard needs a launch,
  it checks the published runner version, request features, engine pin and
  PDK variant once for all recovery launches, then probes each shard again,
  so one that started meanwhile is collected. Under `enforce`, a version
  mismatch stops the launches still needed with
  `batch_runner_version_mismatch`.
  `--collect-partial` collects finished shards without reading the pointer
  or launching any jobs.
