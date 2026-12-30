- **`klt sim --attach` of a completed run's shard map says how to get the
  report** (#12139). A run that completes retires `batch-shards.json`, so a
  later `--attach` of that path used to fail as an unreadable map with no way
  forward. When `batch-complete.json` sits beside it, the error now names that
  record and gives the `--resume -o DIR` command for the same request and
  `--report-out`; `--resume` still refuses a changed request or circuit.
