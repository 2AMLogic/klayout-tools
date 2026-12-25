- docs: `klt sim`'s reference no longer promises that an explicit
  `--max-units-per-job` / `batch.max_units_per_job` cap is honoured over the
  fleet's whole-job ceiling without excepting deck lists. For a corner
  request the cap is still honoured with a stderr warning (#4982), and the
  refusal applies only when a single unit's own bound exceeds the ceiling. A
  deck list is different: a cap slices it by count and never sizes slices by
  time, so with a cap or `job_ceiling_check: "split"` in play any planned
  slice over the ceiling is refused with `batch_job_ceiling_exceeded`, even
  under the default `"warn"`, even when the cap is at least
  the deck count and leaves the list as the one slice an uncapped run would
  only have warned about. The `--max-units-per-job` entry, the
  `batch.max_units_per_job` row, "Opt-in auto-split", "Stating the bound" and
  "Deck-list jobs and the fleet's whole-job ceiling" now say so and name
  `batch.job_timeout_s` as the way to state a deck list's real whole-job
  bound; a stated bound over the ceiling is still refused when a cap or
  `"split"` is in play. The deck-list `--dry-run` entry says an over-ceiling
  list stays `valid` only with no cap or `"split"` in play. No behaviour or
  JSON schema change (#11105).
