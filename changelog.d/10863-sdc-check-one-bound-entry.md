- **`klt sta`'s `sdc_check` reports an SDC I/O delay on the bound a one-bound
  entry leaves out** (#10863, 2026-12-24; additive -- **no** `schema_version`
  bump). An `input_delays` entry with only `min_ns` or only `max_ns`
  constrains just that bound of its port, but the drift check skipped the
  omitted bound without looking at the SDC. Against
  `set_input_delay ... [all_inputs]`, which sets both, `sdc_drift.status`
  read `"match"` while the report was timed without the constraint the SDC
  puts on that bound. The omitted bound is now one mismatch per all-ports
  line that sets it: `subject` is the port, `sdc_value` the line's value,
  `request_value` is `null`, `bound` the omitted bound and `line` the
  `[all_inputs]` line -- the record shape of #10687, and the same for a
  secondary clock port's entry. `output_delays` entries behave the same
  against `[all_outputs]`. A line that names the port for that bound is still
  reported once, from that line, and a line that sets only the bound the
  entry gives adds no record. **An unchanged request and SDC can go from
  `match` to `drift`**: the difference was already in the session. To
  constrain both bounds of a port, give the entry both bounds.
