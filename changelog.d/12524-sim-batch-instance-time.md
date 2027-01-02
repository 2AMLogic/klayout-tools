- **`klt sim --backend batch` reports estimated instance time and cost per
  job and for the request** (#12524; additive -- a new `instance_time` object,
  no `schema_version` bump). A report carried the runner's own
  `elapsed_seconds` and the client's `client_*_at` times, and neither bounds
  what a job occupied an instance for: the first misses the boot and any
  earlier launch, the second includes upload, polling and the wait for
  collection. Each job's block
  now has `instance_time`, read from the fleet's launch and completion
  records: `estimated_instance_seconds`, the `source`
  (`fleet_completion_record`) and `basis`
  (`launch_request_to_last_worker_status`), one `attempts[]` entry per launch
  -- a Spot relaunch is a second attempt -- and an `estimated_cost` in USD
  when the fleet priced it. A split corner run (`fleet[]`) and a split deck
  list (`shards[].remote`) get a sum beside the list, with a positional
  `jobs[]` that keeps a lost shard's index.
  Jobs that ran side by side add up, the gap between two attempts is nobody's,
  and a job named twice counts once. Nothing is accumulated on the client, so
  `--attach` and `--resume` never count an attempt twice. An invocation reads
  the ledger only for the jobs it followed. A `--resume` does not read a job an
  earlier invocation finished again: its sum covers every job of the run from
  the readings the run kept, and is `partial` when one has none. A
  `--resume` that replays a finished run makes no fleet call and re-emits the
  reading the run recorded. An attempt without a
  valid completion record of its own -- not written yet, unreadable,
  malformed, or naming another job -- is unknown, never `0`: the total is then
  `null`, `status` says `partial` or `unknown`, and `known_instance_seconds`
  is the labelled subtotal. The fleet writes a completion record after the job
  ends, so a report written at collection often says `unknown`; a later
  `--attach` reports it. No field claims an instance launch time, a
  termination time or billed seconds. The read is one bounded, best-effort
  call per job: it changes no verdict, exit code or launch count, and copies
  no instance, image, region or bucket identifier. See `docs/cli/sim.md`,
  "Instance time and estimated cost".
