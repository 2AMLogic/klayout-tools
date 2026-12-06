- **`klt sim --resume` keeps an environment-selected `batch` backend when
  the output directory retains the state of a batch run**
  (issue #8915, behavior fix — `klt sim` `schema_version` unchanged, no JSON
  field added): under `KLT_SIM_BACKEND=batch` with no `--backend` flag and
  no `request.backend`, a resume stepped back to `local` before it looked at
  `-o`, so `klt sim request.json --resume --wait-for-capacity 600 -o <dir>`
  exited 1 with `--wait-for-capacity requires backend 'batch' (got 'local')`,
  and the same command without that flag dispatched the outstanding units on
  the submitting host. A `batch-shards.json`, `batch-receipt.json` or
  `batch-complete.json` in `-o` now keeps a batch-compatible resume on `batch`: it harvests
  the retained shard map, re-attaches through the receipt or re-reports the
  completion record, and dispatches only the outstanding units to the fleet,
  one unit left included. The report records `environment.backend` as
  `{"resolved": "batch", "source": "env", "requested": "batch"}`. A resume
  with none of those artifacts — a local `checkpoint.json` alone — still runs
  locally, as does an explicit `--backend local`; state written for another
  request is still refused with `resume_fingerprint_mismatch` or launched
  afresh.
