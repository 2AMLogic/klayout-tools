- **`klt mom` two-port winding result compared with a full-wave FEM** (#10061).
  `examples/em/spiral_two_port/compare.py` solves the benchmark spiral with
  `klt mom` and with geode-fem, over a ground plane and over the conductive
  wafer, and records the Q peak, the self-resonant frequency and the 1 GHz
  reactance with mesh, box, sampling and interpolation errors. The solvers disagree by more
  than those errors: the lumped shunt puts the self-resonance low (#11946),
  and `R_dc` omits current crowding, which the lumped shunt partly offsets in
  the Q peak (#12006). All 13 FEM runs drive the same terminal as `klt mom`.
  The MoM validation guide gives the values and error estimates for both stacks.
