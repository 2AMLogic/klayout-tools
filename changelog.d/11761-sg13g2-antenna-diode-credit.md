- **`klt erc --pdk ihp-sg13g2` credits connected protection diffusion** (#11761).
  A gate whose net contacts more than 0.16 µm² of non-gate diffusion is now
  graded against the IHP runset's with-diode metal limit (`Ant_e`, 20000)
  instead of `Ant_b` (200), so a previous `violate` can become `pass`. Spec
  `antenna_limits` keep precedence. The credit is withheld from a level whose
  ratio cannot be established over the completed net (gates joined only higher
  up, with a large metal area, or another net contacting the same diffusion). Each graded gate gains `antenna_diode`
  (connected diffusion area, marked-diode area, eligibility, or why they could
  not be assessed), and a level over `Ant_e` can report the new `remedy.type`
  `area_reduction`.
