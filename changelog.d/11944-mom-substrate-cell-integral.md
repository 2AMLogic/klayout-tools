- **`klt mom`'s substrate eddy-current correction no longer depends on the
  cell size** (#11944). It sampled the kernel at cell centres, so a conductor
  whose image was close compared with `segment_size_um` got a correction
  several times too large and a series inductance far too low, with no
  warning. The kernel is now integrated over each pair of axial cells.
  `substrate_impedance_*` values move, most on coarse meshes, and so does
  everything derived from them in `winding_two_port`. The sweep's own
  `impedance_matrix_*` is unchanged, and its cell-size requirement remains
  (`docs/cli/mom.md`).
