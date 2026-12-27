- **`klt pex --attach` keeps the sharded legs' `batch-shards.json` after a
  failed or partial attach** (#10804). The maps were removed whenever an
  attach reached the end of the run, including when a shard was still running
  at the poll timeout (`batch_poll_timeout`) or stuck after a Spot
  interruption (`batch_job_interrupted`), or when a leg raised, came back
  with a lost shard or was never attempted -- the paid shard jobs could then
  no longer be collected through `klt pex`. The maps are now removed only
  when every leg of the manifest was collected with no failure, no lost shard
  and no corner that never ran; otherwise all of them are kept, those of the
  legs that did collect included (all or nothing: a repeated `--attach` runs
  every leg again and cannot collect a leg whose map is gone). This holds for the
  extracted and the device-only side alike, and for a device-only leg skipped
  because the extracted leg failed. Re-running the same `--attach` collects
  what has finished in the meantime; a shard whose job no longer exists
  stays lost. A fully successful attach still removes the maps (#4721). See
  `docs/cli/pex.md`, "Recovery" under `--hosts`, `--resume`.
