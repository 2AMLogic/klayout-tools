- **`klt sta` takes a per-corner value for each `input_delays` /
  `output_delays` bound** (#11280; additive -- **no** `schema_version`
  bump). `clock_period_ns` and `clocks[].period_ns` already accepted a
  `{corner: value}` map with `pdk.corners`, but a port whose arrival window
  differs by corner -- an async reset released later on the slow corner --
  needed one request per window, merged by the caller. Under `pdk.corners`,
  an entry's `min_ns` and/or `max_ns` may now be `{"<corner>": <ns>}` whose
  keys equal the `pdk.corners` names exactly, the same rule as a per-corner
  period: each corner's session is timed with that corner's value, on every
  interconnect (SPEF) corner of it. A scalar and a map can be mixed within
  one entry, the per-entry `clock` keeps working, and `min_ns <= max_ns` is
  enforced for every corner with the corner named in the error. A missing or
  extra key, an empty map, or a map without `pdk.corners` is a request error
  naming the port and the bound; map values follow the scalar rules (finite,
  non-boolean, negative allowed). `sdc_check` compares a mapped bound like a
  per-corner period: an SDC value equal to any corner's value is `match`,
  one equal to none is a mismatch whose `request_value` is the whole map.
  The response's `io_constraints` echoes the map as requested. Requests with
  scalar bounds only generate byte-identical Tcl and responses; the all-port
  `input_delay_ns`/`output_delay_ns` stay numbers, and `klt place-and-route`
  (no `pdk.corners`) refuses the map. The SDC comparison half of
  `_sta_sdc_check` moved to the new leaf `_sta_sdc_compare` to keep the
  per-file size ratchet; no behaviour change besides the mapped bound. See
  `docs/cli/sta.md`, "Per-port I/O delays".
