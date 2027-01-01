- **Blocking sharded `klt sim --backend batch` runs retry capacity refusals
  while other shards run** (#12554). Corner and split deck requests can use a
  free slot after their capacity wait expires and still keep all configured
  retry passes. Set `--capacity-retries 0` to disable both.
