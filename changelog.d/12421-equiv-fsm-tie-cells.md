- Fixed a false `fsm_reset_mismatch` in `klt equiv` with `yosys-sequential`
  and `fsm_encoding`. Flattening both designs before cleanup preserves the
  constants that tie cells and submodules drive on unread wire bits (#12421).
