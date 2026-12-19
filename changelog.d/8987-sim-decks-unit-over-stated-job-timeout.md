- **`klt sim` warns when a `decks[]` unit's `timeout_s` exceeds a stated
  `batch.job_timeout_s`** (issue #8987, additive -- `klt sim`
  `schema_version` unchanged, no JSON field added): a deck-list request with
  `batch.job_timeout_s` had its *stated bound* compared with the fleet's
  whole-job ceiling, but no unit's own `timeout_s` was compared with
  anything, so a deck budgeted above the bound (`timeout_s: 9000` under
  `batch.job_timeout_s: 3400`) passed `--dry-run` and the submit silently;
  the job was then killed at its bound and every unit it held was reported
  `batch_job_timeout` before that unit's timeout could fire. Before any S3
  write, and in the side-effect-free `--dry-run`, such a unit is now
  announced as an advisory `klt sim: warning:` naming the largest such unit,
  how many are over the bound, and the fix (lower `decks[].timeout_s` to at
  most the bound, or raise `batch.job_timeout_s`; a unit also above
  `max_job_seconds` is told the ceiling is the effective cap). The warning
  is advisory under every `batch.job_ceiling_check` mode -- no refusal, no
  new `error.code`, and `environment.remote.job_ceiling` is unchanged.
  `--batch-set` announces it at the member's submit, not in its silent
  preflight, and a split announces each affected slice. A unit equal to the
  bound passes; with no stated bound the serial-bound warning stays the only
  signal. See `docs/cli/sim.md`.
