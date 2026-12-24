- **`klt sta` accepts a per-clock duty cycle and emits `create_clock -waveform`** (#11013).
  An optional duty cycle -- the clock's high time as a percentage of its period -- is
  declared as `constraints.clock_duty_pct` for the `clock_port`/`clock_period_ns`
  shorthand and as `duty_pct` on a `constraints.clocks[]` or
  `constraints.virtual_clocks[]` entry. Each declared clock is created with
  `create_clock -name <n> -period <P> -waveform {0 <P * duty_pct / 100>}`, so the
  opposite-edge setup/hold checks of a non-50 % clock are timed at its extremes and
  `electrical_checks.min_pulse_width` measures its real high and low times. Like
  `period_ns`, the value may be a `{"<corner>": <value>}` map with `pdk.corners`
  (same exact-key rule), and `clock_targets` echoes the declared duty (`duty_pct`,
  the map form at the top level and each corner's resolved number in that
  `corners[]` entry's own `clock_targets`). A value that is not a finite number
  strictly between 0 and 100 (booleans included), an empty map, or a map with
  missing or extra keys or without `pdk.corners` is a request error (exit 1 under
  `--format json`) raised before the engine runs, as is `clock_duty_pct` combined
  with `constraints.clocks`. A request without the field generates the same Tcl
  and response as before. `fmax_mhz` does not follow the declared edges: that
  estimate still uses only same-clock, same-edge, single-cycle paths. `klt
  place-and-route` is unchanged (sibling issue #11014).
