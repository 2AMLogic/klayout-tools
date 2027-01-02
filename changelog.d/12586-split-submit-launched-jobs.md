- **A split `klt sim --submit-only` now lists confirmed launches in
  `error.launched_job_ids` when another shard is refused for capacity** (#12586).
  Retry in the same `-o` directory to avoid launching those jobs twice.
