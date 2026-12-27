- **`klt place-and-route` accepts a per-clock duty cycle** (#11014).
  Set `constraints.clock_duty_pct` on a shorthand clock or `duty_pct` on a
  `constraints.clocks[]` root. Every timing session uses the declared falling
  edge. The JSON response echoes `duty_pct` on that clock's `clock_roots[]`
  row at the top level and in each `stages[]` entry. A period-only virtual
  clock with a declared duty is echoed as a top-level `virtual_clock` object
  with `name`, `period_ns` and `duty_pct`.
