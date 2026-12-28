- **`klt lvs --check` echoes the committed report's own LVS verdict** (#11112,
  additive — `schema_version` unchanged). Under `--check`, the top-level
  `status` is the *check's* verdict — `match` means the committed report
  still holds — so a committed `mismatch` report that still reproduces
  printed `status: match` (exit 0) and, in text mode, never showed its own
  verdict: a verified mismatch read as a verified clean compare. Both modes
  (`--check` and `--check --rerun`, JSON and text) now carry
  `report_status` and `report_error_count`, copied from the committed
  report's `status` and `error_count` and omitted when it lacks the field.
  `status` and the exit code are unchanged; a gate on the LVS verdict reads
  `report_status`, never `status`. Other verbs' `--check` output is
  byte-identical. See `docs/cli/lvs.md` ("`--check` / `--rerun`") and
  `docs/json-contract.md` ("Verifying committed evidence").
