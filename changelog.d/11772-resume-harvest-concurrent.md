- **`klt sim --resume` collects a retained shard map's finished shards up to
  eight at a time, and keeps its progress when stopped** (#11772). On a
  sharded `batch` request, `--resume` harvests every already-finished shard
  before it launches anything, and the harvest went one job at a time -- a
  status read plus an output download per shard -- so each continuation of a
  long campaign spent more of its session re-reading finished work, and a
  session killed part-way through the harvest downloaded the same shards
  again next time, since the corners and the `collected` stamps were written
  only after the whole loop. Shards are now collected through a pool of at
  most eight, so the outstanding units' launch no longer waits out `F`
  serial downloads; each collected shard's corners go into `checkpoint.json`
  and its map entry is stamped `collected` as soon as it is collected, so
  the next `--resume` into the same `-o` downloads only the shards that had
  not been collected. A collection launches nothing, so
  `batch.max_concurrent_jobs` (paid jobs in flight) does not bound it.
  Whatever order the shards complete in, the report is the serial harvest's:
  corner order, `environment.remote.fleet[]` order and `resumed` flags, the
  `resumed` corner count, the shard map's states, and the dispatch planned
  from the harvest's probe record -- no finished, running or unconfirmed
  shard is launched again. A stop during the harvest waits for the
  downloads in flight (at most eight) and keeps the shards that complete. A
  harvest records the checkpoint once per collected shard and once for the
  set, never per corner (#9507). The harvest moved to
  `sim_batch_harvest.py`; `sim_batch_resume` re-export remains. See
  `docs/cli/sim.md`, "Lost and interrupted shards are resumable too".
