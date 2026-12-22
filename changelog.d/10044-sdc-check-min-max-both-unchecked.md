- **`klt sta`'s `sdc_check` leaves an I/O-delay line that carries both `-min`
  and `-max` unchecked** (#10044, 2026-12-20; **no** `schema_version` bump).
  The reader resolved the bound sides with `-min` first, so
  `set_input_delay -min -max <v> -clock <clk> [get_ports <p>]` -- and the
  `-max -min` order, for scalar and bus-bit ports alike -- was read as a
  `-min`-only line: the `-max` flag was dropped silently, the line was absent
  from `sdc_drift.unchecked` and `unchecked_supported_count` stayed 0, so a
  request constraining only the min bound reported `status: "match"` with a
  zero count although the SDC constrains the max bound too. Such a line is now
  `unsupported option or argument form` in `sdc_drift.unchecked` and counts in
  `sdc_drift.unchecked_supported_count`, as a `set_clock_uncertainty` line
  with both `-setup` and `-hold` already did. A line with exactly one of the
  flags, or neither, parses as before.
