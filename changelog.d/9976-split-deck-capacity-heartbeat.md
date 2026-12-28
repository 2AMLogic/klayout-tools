- **`klt sim` names the slices of a split deck list that wait for fleet
  capacity** (issue #9976, additive -- stderr only, no `schema_version`
  bump). A `decks` request split by `batch.max_units_per_job` /
  `--max-units-per-job` launched each slice from its own thread but printed
  nothing about a slice the profile was too full to launch: for the whole
  `--wait-for-capacity` budget stderr stayed silent while `launch` was
  retried, and again when the wait ended with the slice unlaunched
  (`batch-shards.json` held it `submitted` with `launched_at: null`). The
  split now feeds the capacity watch the corner path uses. While a slice
  waits, `klt sim: waiting for capacity: K of M shards pending, W waiting on
  a launch (last refusal: <code>); waiting: shard <i> (<job id>) [<code>,
  capacity wait budget <N>s], ...` names every waiting slice with its own
  refusal code and the effective `capacity_wait_s`; a wait that ends
  unlaunched prints the corner path's terminal line once, unthrottled:
  `klt sim: shard <i> (<job id>): launch refused [<code>] -- <why nothing was
  waited for>; shard left submitted, not launched`. A launch failure that is
  not a capacity refusal prints neither. The heartbeat is shared with the
  corner path and now throttles on the set of waiting shards instead of their
  number, so under `--max-concurrent-jobs` a shard that starts waiting in the
  place of one that launched is reported on its first refusal. Repeat reports
  for the same set are at least five minutes apart. A run that names no
  waiter keeps its line as before.
  Stdout and the report are unchanged: a refused slice is still reported on
  its own decks and the other slices' units are kept. See `docs/cli/sim.md`,
  "Capacity refusal and `batch_no_capacity`".
