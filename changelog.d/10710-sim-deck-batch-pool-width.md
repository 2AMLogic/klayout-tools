- **A batch deck list that omits `options.max_workers` now runs on the
  documented physical-core pool** (#10710). `klt sim --backend batch` with
  `decks[]` used to hand its worker no `--max-workers`, so the job fell back to
  `local-parallel`'s own `os.cpu_count() // 8` estimate -- about two decks at
  a time on a 16-vCPU instance, where eight were promised -- and nothing in
  the report said so. The deck job command now asks for
  `--max-workers "$EDA_PHYSICAL_CORES"` the way a corner job does. An explicit
  `options.max_workers` or `--max-workers` still wins, a runner image whose
  harness does not export the variable keeps the fallback, and the host and
  memory caps stay the worker's. More decks now run at once, so a memory-heavy
  list should declare `options.mem_per_worker_mb`.
- A batch deck worker records its pool in the job's `pool.json` before its first
  deck starts
  (#10710). A job killed at its whole-job limit before it published a report
  now carries the width it ran at as `environment.max_workers` (with
  `mem_per_worker_mb` and `memory_cap` when the memory cap applied), and an
  `options.max_workers` the worker narrowed is reported in
  `environment.remote.pool_diagnostic` as it is for a collected report. A job
  from a runner image predating the record leaves the width `null`.
- A split deck report carries each shard's observed width as
  `environment.remote.shards[].max_workers` (`null` when unknown), and its
  `environment.max_workers` is the one width every shard observed -- `null`
  when they differ or any is unknown, no longer the first slice's (#10710).
- Before any upload, a deck list that omits `options.max_workers` under a
  stated `batch.job_timeout_s` gets a `klt sim: warning:` when its decks'
  `timeout_s` budgets can outlast the limit on the assumed pool (#10710). The
  advisory names the assumed width and its basis, the limit and a remedy, and
  calls the estimate conditional. It never refuses and leaves `job_ceiling`
  as it was.
