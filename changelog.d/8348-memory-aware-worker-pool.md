- **`klt sim --backend batch` now honours `max_workers`, and the pool can be
  capped by memory** (#8348, 2026-11-30). `options.max_workers` and
  `--max-workers` used to be dropped before the batch job was staged, so the
  worker always ran `--max-workers "$EDA_PHYSICAL_CORES"`. They now reach the
  staged request on the one-job, sharded, `--submit-only` and `--batch-set`
  member paths (CLI value wins). Deck-list requests are unchanged. The new
  `options.mem_per_worker_mb` lowers the `local-parallel` pool to what fits
  the running host's `/proc/meminfo` less 2 GiB, with one stderr notice.
  Corner reports gain `environment.max_workers` (plus `mem_per_worker_mb` /
  `memory_cap` when the option is set).
