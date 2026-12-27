- **Fixed**: a square capacitor or diode plate now states its drawn side on the
  bound `X` card `klt extract --pdk` writes (#10526). A gf180mcu MiM plate drawn
  63.3 µm square came out `c_length=63.300001U c_width=63.299999U`, and one drawn
  50.005 µm square `c_length=50.005001U c_width=50.004999U`: the sides are
  recovered from the extracted area and perimeter, and for a square the rounding
  those two doubles carry turned the quadratic's zero discriminant into ±1e-12,
  which the square root widened to 1e-6 µm. A discriminant within float noise of
  zero, either sign, now reads as the square it is, on every deck's bound
  capacitor and diode cards and in the parasitic square count. A plate even 1 nm
  off square keeps both its distinct sides.
