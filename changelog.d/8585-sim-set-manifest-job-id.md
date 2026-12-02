- **`klt sim --batch-set`: a frozen `set-manifest.json` row's `job_id` now
  agrees with its own `job_ids`** (issue #8585, 2026-12-02, fix, no
  `schema_version` change): a member's `job_ids` list and its scalar
  `job_id` are written in two flushed steps, so a member abandoned between
  them kept the first shard's id as its single `job_id` while `job_ids`
  already held two. `_Manifest.finalize` now derives the scalar from the final
  list on every freeze — the one id, or `null` for zero or several — matching
  the returned envelope and the rule documented in `docs/cli/sim.md`.
