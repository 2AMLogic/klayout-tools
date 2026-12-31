- **`klt sim` can `alter` a resistor's AC-only value** (#11994): `"R1.ac"` in
  `analysis_steps[].alter`, and `"field": "ac"` on an `R` target in
  `analysis.passes`, change the small-signal load without moving the operating
  point. `C`/`L` have no AC value and stay refused; a resistor entry in
  `passes` must state `field`. An older runner rejects the new form at
  validation.
