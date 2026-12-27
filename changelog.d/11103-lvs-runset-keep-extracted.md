- **`klt lvs --engine klayout-runset` honours `options.keep_extracted`** (#11103, 2026-12-24).
  The runset engine refused the option, so the layout-side netlist it compared
  could not be retained: the report carries a device's parameters only when the
  device fails to pair, and a geometry-extraction fix (a spiral, a meander
  resistor) was invisible from the report exactly when it worked. With
  `options.keep_extracted: true` the layout-side netlist the runset left in its
  `.lvsdb` is now written to `<request-dir>/.klt/lvs/<top>.spice` -- the
  `klayout` engine's own location -- on a `match` and on a `mismatch` alike, and
  `environment.extracted_netlist` names it. Because KLayout's stock writer gives
  a built-in class's card its primary parameter alone (`RR1 a b 10 RES`), a
  SPICE comment above every card lists the device's class and every parameter,
  paired or not. The option is not echoed in the report's `options` block, so
  `--check --rerun` writes no file and reports no drift; `portable_paths`
  applies to the reported path. A non-boolean value or a netlist that cannot be
  written is an application error (exit 1), as is a destination that is one of
  the run's own inputs (a retained netlist fed back as the reference). `/`, `\`
  and `%` in a top cell's name are percent-encoded, and a failed write leaves no
  partial file. Omitted or `false`, nothing changes.
