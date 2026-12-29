- **`klt sim` warns about an unknown key under `remote`** (#12019). A request
  carrying `remote.max_units_per_job` was submitted as one job holding every
  unit, with nothing said. Every unrecognized `remote` key is now named in a
  stderr warning (and in a corner `--dry-run`'s `warnings[]`), and this one
  points to `batch.max_units_per_job` / `--max-units-per-job` (for a command
  list it says the list runs as one job). A `--batch-set --dry-run` lists it
  in the member's plan, and a run ending in the JSON error envelope carries it
  in `error.warnings[]`. The batch job-ceiling message now offers the unit cap
  beside `remote.hosts`.
