- **`docs/cli/sim.md` states the phase unit of a `.meas ac` card**
  (#11275). `vp(<node>)` returns **radians**, ngspice's default angle unit; a
  report that read `-1.26263` as a wrong phase for an expected `-72.3` was
  reading the same number in the wrong unit. The new "Phase in a `.meas ac`
  card: `vp()` returns radians" section shows `options.ngspice_init:
  ["set units=degrees"]` for degrees, says the setting covers the whole
  ngspice session (control-language trigonometric functions included), that
  `ph()` is not a `.meas` signal (it fails with `no_such_vector`; use
  `vp()`), and that an off-grid `AT=` is interpolated per quantity, so
  mutually consistent values need the requested frequency on the sweep grid.
  Documentation only; no code, request or report field changes.
