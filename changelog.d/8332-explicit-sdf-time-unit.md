- **`klt sta` `sdf_time_unit` and `klt place-and-route`
  `post_route_sdf_time_unit` deliver the SDF in an explicit time unit**
  (issue #8332, 2026-11-30, additive — `schema_version` unchanged on both
  verbs): OpenSTA's `write_sdf` always writes the Liberty `time_unit`
  (`set_cmd_units -time` does not change it), so on a ps-Liberty PDK with ns
  Verilog models — public ASAP7 — `klt functional-verification` refused both
  producers' own export (#7983). The new optional field (`"1ps"`, `"1ns"` or
  `"1us"`, only with `sdf: true` / `post_route_sdf: true`) rewrites the
  written file exactly: the `TIMESCALE` header and every delay and
  timing-check value move by a power of ten as decimal strings, nothing
  else changes, and an unsupported time-bearing construct is an error that
  delivers no file. The report adds `sdf.time_unit`/`converted_from`
  (`klt sta`) or `spef_sta.sdf_time_unit`/`sdf_converted_from`/
  `sdf_content_hash` (`klt place-and-route`), hashing the delivered bytes.
  Omitted, both producers' SDF and JSON are unchanged. Measured on a routed
  ASAP7 pair, a timed Icarus bench sees 0.080 ns / 0.790 ns (0.02 / 0.2 pF)
  with the converted file. See `docs/cli/sta.md`, "Explicit SDF time unit".
