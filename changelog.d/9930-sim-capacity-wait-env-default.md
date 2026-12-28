- **`klt sim` takes a capacity-wait default from the environment, and
  documents how a block harness should drive it** (#9930). `KLT_BATCH_CAPACITY_WAIT_S`
  is a client-side default for `batch.capacity_wait_s` on `klt sim` batch
  launches: resolution is `--wait-for-capacity` > `batch.capacity_wait_s` >
  `$KLT_BATCH_CAPACITY_WAIT_S` > `0`, so an explicit `0` from the flag or the
  request still forces one attempt, and a harness that drives `klt sim` from
  many repositories sets the wait once per environment instead of passing
  `--wait-for-capacity 600` on every call. A command-list request refuses the
  flag (exit `1`), so `batch.capacity_wait_s` is its only override, and a
  budget that runs out is an exit-`4` report with a `batch_no_capacity` unit
  diagnostic on stdout, not the exit-`1` envelope. A `--batch-set` validates
  every launching member's selected budget, command lists included, before
  any member submits. A selected value must be a finite
  number `>= 0` of seconds (blank counts as unset; it is read, and validated,
  only when neither the flag nor the request gave a budget), else the submit
  is refused before any S3 write naming the variable. Like the other
  `KLT_BATCH_*` fallbacks it is host configuration for submission. Dry runs,
  job status, listing, cancellation and attach work independently of it.
  Corner-sweep reports record the configured seconds and `source: "env"` in
  `environment.remote.capacity_wait`, per launched `fleet[]` member under
  sharding. `docs/cli/sim.md` gains "Driving `klt sim` from a block
  harness": the subprocess contract (`klt sim <request.json> --backend batch
  --format json [--report-out <path>]` -- a report on stdout for exit `0`/`3`/
  `4`, the error envelope as the last document on stderr for exit `1`, after
  the batch backend's progress lines; argparse owns exit `2`), the in-process
  `klayout_tools.sim.run_sim(request_path, backend="batch")` form, where the
  `--report-out` file goes, and a reference submit with a caller-supplied
  stderr callback exercised against a stub fleet in `tests/test_sim_harness_snippet.py`.
