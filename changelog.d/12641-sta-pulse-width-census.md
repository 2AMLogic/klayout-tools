- **`klt sta` can skip the full pulse-width table on large designs** (#12641).
  Set `"min_pulse_width_census": false` in the request to keep pulse-width
  violations, timing, power and SDF output while omitting the pulse-width
  counts and all-check margin. The full census remains the default.
