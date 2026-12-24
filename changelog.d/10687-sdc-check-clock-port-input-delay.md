- **`klt sta`'s `sdc_check` reports an SDC input delay on a clock port the
  session leaves out** (#10687, 2026-12-23; additive -- **no** `schema_version`
  bump). The comparison took the scalar `input_delay_ns` as the request's
  value for every port without an `input_delays` entry, the declared clock
  ports included, although the session applies that scalar to none of them
  (issue #10494). An SDC that delayed a clock port therefore read
  `sdc_drift.status: "match"` while the report, timed without that delay,
  could lack a violation the SDC implies. Now a
  `set_input_delay` line naming a declared clock port (`clock_port` or a
  `constraints.clocks` port; virtual and generated clocks do not count) with
  no `input_delays` entry gives one mismatch per bound the line sets, with
  `request_value: null`, even when its value equals `input_delay_ns`; that
  includes the primary clock port, on a request with one clock or several.
  On a request with several port clocks, an `[all_inputs]` line gives one
  mismatch per bound for each secondary clock port with no `input_delays`
  entry (`subject` is the port, `sdc_value` the line's value, `line` the
  `[all_inputs]` line), and a port the SDC names explicitly for that bound is
  reported from the explicit line only. The primary clock port stays out of
  the `[all_inputs]` comparison, so a single-clock request still reads
  `match`. **An unchanged request and SDC can go from `match` to `drift`**:
  the difference was already in the session. To delay a secondary clock port,
  give it an `input_delays` entry, which the session applies; otherwise drop
  the SDC line. `set_output_delay` comparisons are unchanged.
