- **A split `klt sim --submit-only` reports every unconfirmed launch in
  `error.unconfirmed_job_ids`** (#12569). For deck lists and corner grids,
  an unconfirmed launch takes precedence over a retryable capacity refusal.
  `batch_launch_unknown` names the first such job in shard order in
  `error.job_id`. An interrupted submit keeps `batch_client_interrupted`.
