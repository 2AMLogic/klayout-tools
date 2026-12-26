- **`klt mom` reports substrate eddy-current loss and the frequency-dependent
  inductance shift** (#10060, phase 3 of #10057). With a `dielectric_stack` and a
  frequency list, every `full_wave_sweep` entry carries
  `substrate_impedance_real_ohm` and `substrate_impedance_imag_ohm`: the
  magneto-quasistatic correction the conductive layers and ground plane add to
  each conductor pair's series impedance, additive to the full-wave impedance
  matrix. Zero conductivity without a ground plane gives exactly zero; with a
  ground plane it is the closed-form image current. A conductor overlapping a
  conductive layer or a z-directed bar is refused in a swept request.
