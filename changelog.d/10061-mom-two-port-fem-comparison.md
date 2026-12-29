- **`klt mom` two-port winding result compared with a full-wave FEM** (#10061).
  `examples/em/spiral_two_port/compare.py` solves the benchmark spiral with
  `klt mom` and with geode-fem, over a ground plane and over the conductive
  wafer, and records the Q peak, the self-resonant frequency and the 1 GHz
  reactance with mesh, box and sampling errors. The solvers disagree by more
  than those errors: the lumped shunt puts the self-resonance low (#11946),
  and `R_dc` omits current crowding, which the lumped shunt partly offsets in
  the Q peak (#12006). The recorded FEM runs drive the
  opposite terminal to `klt mom`'s port 1, so the FEM differences are
  provisional. See the MoM validation guide. No solver behaviour or JSON field changes.
