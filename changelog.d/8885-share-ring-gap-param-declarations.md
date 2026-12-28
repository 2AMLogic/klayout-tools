- refactor(gen): the `ring_gap_side`/`ring_gap_um`/`ring_gap_offset_um` PCell
  param declarations are shared by `guard_ring`, `well_island`, `mos_array`,
  `diff_pair`, `bjt_array` and `esd_device` through one
  `declare_ring_gap_params` helper; the `klt gen --list` output is unchanged
  (#8885).
