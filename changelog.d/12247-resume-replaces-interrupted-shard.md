- **One `klt sim --resume` replaces a shard job that stays `interrupted`**
  (#12247). A sharded `batch` resume planned its jobs before the interrupted
  grace had been checked, so a Spot-reclaimed shard kept its old grouping, and
  when that grouping no longer fit the whole-job ceiling, `max_units_per_job`
  or `remote.hosts` its units came back `lost_shard` until a second identical
  `--resume`. The resume's harvest now waits about one poll on an
  `interrupted` job, checks it again, and replaces one that stays interrupted
  before planning, so its units are re-split under the current limits. A job
  that recovers is followed or collected under its original ID, and
  `batch.interrupted_grace_s: 0` still waits on the job. See
  `docs/cli/sim.md`, "Lost and interrupted shards are resumable too".
