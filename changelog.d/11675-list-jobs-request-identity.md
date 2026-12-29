- **`klt sim --list-jobs` and `--job-status` report each batch job's request
  identity** (#11675): `request_sha256`, `unit_count`, `shard_index` and
  `shard_count`. `--list-jobs` given a request also marks each job with
  `own_request`, so a client that lost its scratch directory can find its own
  live jobs. The digest is of the request file as loaded, so submission
  flags need not be repeated.
