- **`klt gen cap_array` draws the PDK `cmim` top contact on sg13g2** (#11782).
  Each unit now has 0.42um `Vmim` cuts at 1.26um pitch under an enclosing
  `TopMetal1` cover (a 7 x 6um plate: 20 cuts, 6.30 x 5.04um), in place of one
  0.22um cut and a 1.64um landing. `spacing_um` is widened where neighbouring
  covers would break `TM1.b`; plates under 1.14um keep the single cut and now
  carry a warning. sky130 and gf180mcu output is unchanged.
