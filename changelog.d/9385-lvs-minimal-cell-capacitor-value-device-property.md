- **`klt lvs` reports a wrong capacitor value on a minimal cell as a named `device.property` error instead of an unmatched cascade** (#9385, 2026-12-08).
  The issue #282 recovery that turns a minimal cell's parameter-only defect
  into a `device.property` entry tested "a parameter differs" against the
  micron-scale float-noise epsilon, so every farad-scale capacitance
  difference read as equal and the recovery declined. On a cell too small for
  `NetlistComparer` to pair on structure, `C1 A VSS 1.007478e-13` against
  `C1 A VSS 100f` reported `device.unmatched` 2 and `net.unmatched` 4, all
  `severity: "error"`, and no `device.property` — pointing at connectivity
  when the defect was a number — where the same shape with `R1 A B 120000`
  against `121k` reported one `device.property` entry (`r` 120000 vs 121000)
  with the cascade downgraded to warnings. The recovery now decides that a
  pair differs on the exact comparison the `options.parameter_tolerance`
  path already used (issue #2946), and names the pair's parameters when they
  differ beyond *relative* float noise, at any parameter scale: the capacitor
  reports one `device.property` error naming `c` (`layout` 1.007478e-13,
  `reference` 1e-13), and the `device.unmatched`/`net.unmatched` cascade as
  warnings. Round-trip noise is still not reported (`l_um`
  0.27999999999999997 against 0.28 beside a real `w_um` difference stays a
  single `w_um` entry). The verdict was and remains `mismatch`; two
  capacitors whose values are equal still `match` with no `device.property`;
  `options.parameter_tolerance` is unchanged. New module
  `lvs_mismatch_params.py` holds `_classify_param_mismatch` (file-size
  ratchet). No JSON field changes.
