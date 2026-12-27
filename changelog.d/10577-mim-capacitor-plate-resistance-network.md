- **A MiM capacitor plate no longer sends its net back to the legacy star
  under `klt pex --resistance-graph --resistance-network`** (#10577). The
  mapper refused a net whenever a card terminal owned no graph port, so a
  capacitor plate -- which the graph gave no port -- kept the whole net on
  the star with `terminal_mismatch`. A plate now attaches where its own
  extracted geometry meets a modelled conductor, as an additive
  `plate@x,y` terminal its card owns: a bottom plate over its device's
  plate overlap on the declared `bottom_plate` metal, a top plate where
  the `top_plate_via` cuts on its own plate land on `top_plate_via_metal`.
  A net carrying a plate and other mapped terminals is written as the
  reduced terminal network, and a two-terminal one as the solved scalar.
  A plate on a metal without a sheet resistance, one whose attachment
  meets no single conductor piece, or one attachment shared by two cards
  still keeps the legacy star with `terminal_mismatch`, so an open
  landing beside a plate is never matched to it by distance. On
  `blocks/gf180-temp-por/output/bias_core.gds` nets `$17` and `$3`
  reduce (10 and 28 resistors), `$26` becomes a scalar, and
  `terminal_mismatch` falls from 4 nets to 2.
