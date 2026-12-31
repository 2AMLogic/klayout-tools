- **`klt erc --pdk gf180mcu` credits connected diodes on metal antenna levels** (#12368).
  Each level graded from the built-in table now divides by the pinned deck's
  `gate area + mf × diode area` (`mf` 2 on thin oxide, 15 on thick), counting
  connected N-diode, P-diode and tapped Nwell area at the fabrication stage of
  that metal, and reports the calculation in `levels[].diode_credit`. This
  changes `verdict`, `status` and the exit code: a protected gate that used to
  violate can now pass. A net with both oxide classes is graded per class, so
  it can now violate where its total-area ratio passed. On a credited or
  mixed-oxide level `antenna_ratio_max` is no longer 400; `antenna_ratio` is
  unchanged. Spec `antenna_limits` keep precedence and get no credit.
