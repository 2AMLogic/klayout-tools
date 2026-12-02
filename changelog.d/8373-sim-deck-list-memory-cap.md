- **`klt sim` deck lists now honour `options.mem_per_worker_mb`** (#8373,
  2026-12-01). The option reached the corner path only (#8348); a deck-list
  request accepted it and silently ran its `local-parallel` pool from cores
  alone, and an invalid value was not refused. The deck path now resolves its
  pool through the same cap (`min(requested_or_default, memory cap)`, floored
  at one), deck reports gain the same `environment.mem_per_worker_mb` /
  `memory_cap` fields, and a `remote`/`batch` deck job forwards the option in
  its worker request so the job instance applies it to its own memory. An
  invalid value is an application error before any upload or launch. Unset,
  nothing changes. A batch deck report no longer carries the
  `batch_max_workers_mismatch` warning when the worker's own memory cap set
  the pool.
