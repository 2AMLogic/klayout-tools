- **`klt mom`: two-port winding result with port Q peak and self-resonance**
  (#10061, part of #10057; the independent-solver comparison follows). A
  lone series winding with a two-entry `ports` array over a `stackup` with
  dielectric layers now reports a two-port network instead of being
  rejected: the winding's series impedance (DC resistance, the sweep's
  retarded self impedance and the substrate eddy-current correction) with
  its layered shunt admittance split equally between its two terminals, as a
  pi network. Each `full_wave_sweep` entry gains `s_parameters` and
  `winding_two_port` (`series_impedance_*_ohm`, `shunt_admittance_*_s`,
  `driving_point_impedance_*_ohm` with port 2 grounded, `port_q`); the
  report gains `winding_two_port_summary` (the port-Q peak and the first
  `Im Z` crossing, each with its bracketing samples or `null` when the sweep
  does not bracket it -- never extrapolated). Terminal ports take no
  `position_um`. Touchstone comments report the same quantities with units
  and sweep coverage; data lines and existing fields are unchanged. A
  winding without `ports` keeps its series-only sweep; the model refuses,
  naming the condition, a winding without dielectric layers or
  `conductivity_S_per_m`, a `position_um` on a terminal port, a
  `frequencies_hz` list that is not strictly ascending, and a winding drawn
  with polygon outlines.
