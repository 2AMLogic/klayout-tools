- **`klt functional-verification` `options.sdf.timing_checks` evaluates negative
  setup, hold, recovery and removal limits** (#11858). A `SETUPHOLD` / `RECREM`
  entry, or `SETUP` + `HOLD` / `RECOVERY` + `REMOVAL` entries on the same
  instance, ports and edges, with one negative limit is now monitored over its
  shifted window instead of being listed as `unsupported_form`. For separate
  entries this also stops the positive side reporting changes the negative
  limit makes legal, so a run that failed on one of those can now pass. A
  negative limit with no paired limit, or with a pair summing to zero or less,
  stays unevaluated and says why.
