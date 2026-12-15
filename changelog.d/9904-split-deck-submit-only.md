- **`klt sim --submit-only` now takes a deck list that `--max-units-per-job` /
  `batch.max_units_per_job` splits** (#9904). It used to refuse one with
  `batch_decks_split_unsupported`, so a long split run had to stay blocking
  for its whole length. It now uploads and launches one job per slice and
  exits `0` with the sharded form (`sharded: true`, `shards[]` with each
  shard's `state`, `manifest_path`), writing the `batch-shards.json` map
  `--attach <map> [--collect-partial]` collects; text mode prints the attach
  command. A profile too full to launch every shard keeps the map: the run
  fails naming each unlaunched shard, its job id and the budget it waited
  out, and re-running the same `--submit-only` command launches only what is
  missing under the same job ids (a different `--wait-for-capacity` is
  allowed; a different request is refused). A shard waiting on capacity is
  now named on stderr in both the blocking and the submit-only run —
  `klt sim: waiting for capacity: ... (last refusal: <code>; waiting: shard
  <i> (<job id>); capacity wait budget <n>s)` at the existing heartbeat
  cadence, then `launch refused [...] -- ...; shard left submitted, not
  launched` when the wait ends without a launch — where it used to print
  nothing. `--attach` remains collect-only and now says which shard was
  never launched; its `--collect-partial` diagnostic names the
  `--submit-only` re-run instead of a plain `--attach` for such a shard.
  Corner sharded submits and unsplit deck lists are unchanged (the text form
  of a sharded corner submit, which raised on `job_id`, now prints).
  Retry and attach recognize workers the fleet started while a map still
  recorded their jobs as pending or submitted. A retry counts active workers
  against the concurrency cap and reports a confirmed cancellation.
  The initial plan records a digest of the bucket. A retry checks the job
  location even when every upload acknowledgement was lost or a shard has
  been collected (`batch_location_changed` when the bucket, `jobs_prefix`,
  `region` or `profile` moved). It returns a shard whose launch command could not be
  spawned to `submitted` and uses worker status to reconcile a launch whose
  acknowledgement was lost. An outcome that remains unknown produces
  `batch_launch_outcome_unknown`. An inconclusive fleet status check before
  dispatch produces `batch_shard_status_unknown`, including in the blocking
  report's deck diagnostics. A later status read that shows the job
  running, finished or cancelled settles that shard: the retry (and
  `--attach` on a deck shard map, which now records it) writes `launched` or
  `cancelled` into the map and drops the earlier status error, so a status
  object that later disappears cannot make the job launch twice. The
  blocking run keeps a slot reserved for such a shard, and for one whose
  launch command ended without a recorded outcome, and does not start
  shards it cannot fit: each is a failed shard with `batch_concurrency_cap`,
  left `pending` in the map under its job ID for `--submit-only`. The slot
  also stays reserved for a job whose collection poll ran out without the
  job ending (`batch_poll_timeout`, `batch_job_interrupted`); that shard
  stays `launched` in the map rather than `collected`. So does one whose
  launch was accepted and whose poll raised on a status it could not
  classify (an explicit `pending`): the slot is kept until the fleet shows
  the job in a terminal state, and a job the poll saw end frees it even if
  its download then failed. A plain `--attach` records what its own
  collection poll saw (`launched`, or `cancelled`) as the poll sees it,
  before any output is downloaded, so a failed download cannot lose it, and
  any `--attach` that collects a job after it ended records it `collected`,
  which releases its `max_concurrent_jobs` slot on later submissions. The
  map path may be a bare file name (`--attach batch-shards.json` from inside
  the output directory). An upload call that
  raised is checked against the fleet by its recorded job ID before the
  shard gives up its slot: a job already running, finished or cancelled is
  not uploaded again and the state that check saw decides the launch step
  -- the map records `launched` or `cancelled`, no command is sent -- so a
  status object that has gone by the next read cannot launch it; an
  unreadable status is `batch_shard_status_unknown` with the slot kept, and
  a job the fleet shows nothing of is an ordinary upload failure. The
  original request can keep `options.resume: true` for split-map submission and attach recovery.
  `--attach` on the map of a blocking `--resume` returns the skipped decks
  from their verified completion records, or reports them as
  `batch_deck_not_submitted` errors.
