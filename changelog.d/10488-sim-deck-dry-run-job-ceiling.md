- **`klt sim --dry-run` of a deck list on `backend: "batch"` reports
  `job_ceiling`** (#10488, additive -- no existing field changes). The dry run
  already ran the submit path's whole-job-ceiling plan and printed its
  warning on stderr, but dropped the assessment, so the selected image
  profile could be read back only after a paid job had run
  (`environment.remote.image_profile`). A `valid` report now carries a
  top-level `job_ceiling` -- the assessment of the planned slice with the
  greatest bound, in the shape a deck `--submit-only` payload reports, in the
  `--report-out` document too. `image_profile` names the selected profile
  (`"simlong"`, or `"sim"` when the request names none), and under the default
  `job_ceiling_check: "warn"` an over-ceiling list stays `valid` with the
  stderr warning's text at `job_ceiling.warning`. `job_ceiling.unit_count` is
  `1` whatever the deck count: the job is assessed as one unit. The stderr
  line, the top-level `warnings[]`, what the dry run refuses and the
  `--format text` output are unchanged, as is a deck-list dry run on any
  other backend (no `job_ceiling`). See `docs/cli/sim.md`.
