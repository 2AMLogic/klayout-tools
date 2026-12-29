- **`klt sim` warns about an unknown key under `remote`** (#12019). A request
  carrying `remote.max_units_per_job` was submitted as one job holding every
  unit, with nothing said. Every unrecognized `remote` key is now named in a
  stderr warning (and in a corner `--dry-run`'s `warnings[]`), and this one
  points to `batch.max_units_per_job` / `--max-units-per-job`. The batch
  job-ceiling message now offers that cap beside `remote.hosts`.
