- **`klt functional-verification` timing-check monitors no longer log one
  check under another's id** (#12080). The tasks `viol` and `eval` in the
  generated `klt_sdf_timing_checks.v` were static, so monitors woken by the
  same event (for example the `SETUPHOLD` and `WIDTH (negedge CLK)` checks of
  one flop at `posedge CLK`) shared their arguments under Icarus. With
  `options.sdf.timing_checks: true`, `timing_checks.evaluated` could be too low,
  with the missing checks listed as `events_never_seen`, and a violation could
  be reported against the wrong instance or check, with another's observed
  separation. Re-run affected benches; no report field changes.
