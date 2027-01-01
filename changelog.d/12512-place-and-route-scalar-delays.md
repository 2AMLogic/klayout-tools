- **`klt place-and-route` reports scalar I/O delays** (#12512). Reports now
  include `input_delay_ns` and `output_delay_ns` when supplied, including zero.
  Regenerate older reports for requests with either scalar to clear the new
  `--check --rerun` drift.
