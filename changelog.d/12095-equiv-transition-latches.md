- `klt equiv` (`yosys-sequential` engine): the register-transition check now
  models level-sensitive latches without set or reset (`$_DLATCH_P_` and
  `$_DLATCH_N_`, including a `latch_map` library latch), so a latch-bearing
  pair that stage 1 cannot decide can be proved `equivalent`, and
  `transition_first` can prove it outright. Latches appear in
  `transition_check.registers`, `register_types` (as `$_DLATCH_`), `compared`
  and `mapping`. Set/reset latches and combinational loops through a latch are
  still `unsupported` (#12095).
