- **`klt mom` keeps the ground-plane image for a conductor on a layer much
  thinner than its panel** (#10662). The layered self term integrated the
  part of the kernel that carries that image with a fixed order-4 rule,
  which stepped over a feature as narrow as the layer, so the capacitance
  came out far too small: 0.645 fF against 1.079 fF for one 1 µm panel on
  a 0.05 µm layer over a ground plane, and 41.02 against 68.30 fF for an
  8 × 8 µm pad on it. The self term now integrates that part in polar
  coordinates until converged and matches closed-form image series to
  3e-9. JSON fields are unchanged; `capacitance_matrix_ff` and the
  `shunt_sweep` matrices move only where a layer thinner than about a
  fifth of the panel lies within that distance of the conductor.
