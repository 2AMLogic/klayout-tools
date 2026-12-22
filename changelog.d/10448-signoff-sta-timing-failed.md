- **A `check_failed` row over a `klt sta` citation names its failing corners**
  (#10448, additive — `schema_version` unchanged): `klt signoff --manifest`
  adds `detail.sta_timing_failed`, one entry per corner that failed the slack
  or `timing_status` rule, with `corner`, `timing_status`, `worst_slack_ns`,
  `worst_hold_slack_ns` and `failed` (`setup`, `hold`, `timing_status`).
  `--format text` prints the same corners under `reason:`, with a control
  character in a corner name or citation shown as its escape. No verdict
  changes, and `--check` still reads `match` for a report committed without
  the key.
