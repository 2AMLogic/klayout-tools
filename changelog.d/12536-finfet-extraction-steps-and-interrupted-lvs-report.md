- **The FinFET extraction names its steps, and a `klt lvs` run ended by a
  signal says what it was doing** (#12536). A flat-option `klt lvs` on a
  24 M-polygon ASAP7 standard-cell block spent 48 minutes in
  `device_extraction` before its caller's `timeout`, with nothing to say
  which operation that was and no report at `-o PATH`. The `asap7` extractor
  now opens `device_recognition`, `l2n_extract_netlist`, `device_combination`,
  `pin_promotion` and `netlist_cleanup` inside `device_extraction`, each with
  its own seconds in `timing.stages` (`timing.extract_layout.stages` for
  `klt lvs`). The three steps after the connectivity call count the extracted
  netlist before they start, and their heartbeat carries the counts through
  the native call, in the default heartbeat-only mode too:
  `netlist_cleanup still running (90s in stage, 515s total) -- 664 devices,
  76859 nets, 66 circuits, 353717 subcircuits`. Extracted netlists, verdicts
  and the existing `timing` keys are unchanged, and `--no-progress` still
  writes nothing. On `SIGTERM` or `SIGINT`, a `klt lvs` run of the `klayout`
  engine now writes an error envelope before it ends, `error.code:
  "interrupted"`, whose `error.interrupted` object names the open stage, its
  seconds, the run's seconds and the last counts; with `-o PATH` the same
  envelope replaces the file, so an older report cannot be read as this
  run's. It is an error, not a verdict: `klt lvs --check` answers `drifted`
  for it and `klt signoff` grades it `kind: "error"`. The process then ends
  by the signal, as before (a shell reports `143` or `130`), and the worker
  and its children end with it. Nothing the worker does after the signal
  counts, and a stderr pipe or output FIFO nobody reads does not keep the
  process alive. `SIGKILL` cannot be handled and writes nothing. `docs/cli/lvs.md` no longer says a FinFET layout is
  extracted flat: the extraction keeps the layout's hierarchy and
  `flatten_layout` inlines the extracted netlist afterwards. It gains
  "Extraction steps on a large block", with per-step times at four block
  sizes: `netlist_cleanup` grows fastest, and no request option avoids it on
  a FinFET deck today. Making that step faster is not part of this change.
