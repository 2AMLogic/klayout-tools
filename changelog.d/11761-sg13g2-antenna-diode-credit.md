- **`klt erc --pdk ihp-sg13g2` credits connected protection diffusion** (#11761).
  A gate whose net contacts more than 0.16 µm² of non-gate diffusion is now
  graded against the IHP runset's with-diode metal limit (`Ant_e`, 20000)
  instead of `Ant_b` (200), so a previous `violate` can become `pass`. Spec
  `antenna_limits` keep precedence. The credit is withheld from a level unless
  its ratio is also within `Ant_e` on the drawn SG13G2 metal and connections,
  which spec `vias[]` and device-body cuts cannot shrink. Each graded gate gains
  `antenna_diode` (connected diffusion area, marked-diode area, eligibility, or
  why they could not be assessed), and a level over `Ant_e` can report the new
  `remedy.type` `area_reduction`.
