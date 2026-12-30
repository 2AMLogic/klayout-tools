- **`klt sim` batch runs bound their concurrent fleet launches** (#11975).
  One process now runs at most a few launcher commands at once (4 on a host
  with 8 or more CPUs; `$KLT_BATCH_MAX_LAUNCHES` overrides), shared across
  shards and `--batch-set` members and leaving room for status polls. After a
  capacity refusal of any kind, not only the shared vCPU budget, launches run
  one at a time until one succeeds. Large `--hosts` runs with free capacity
  launch more slowly than before.
