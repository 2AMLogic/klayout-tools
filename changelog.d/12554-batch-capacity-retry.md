- **Blocking sharded `klt sim --backend batch` runs retry capacity refusals
  while other shards run** (#12554). Corner and split deck requests can use a
  free slot after their capacity wait expires and still keep all configured
  retry passes. Set `--capacity-retries 0` to disable both. Corner retries now
  count jobs that are still running after the client stopped waiting for them
  against `batch.max_concurrent_jobs`. For corners and decks, a job with no
  status or `job.json` now keeps its slot unless the fleet's inventory can be
  read and rules out an instance for it.
