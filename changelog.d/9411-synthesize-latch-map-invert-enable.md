- **`klt synthesize`'s `latch_map` entries accept an optional boolean
  `invert_enable`** (#9411) that maps a latch onto a library cell of the
  *opposite* enable polarity: `latch_map` used to be a 1:1 pin substitution
  only, so an active-low inferred latch (`$_DLATCH_N_`) had no route onto a
  library whose latches are all active-high (gf180mcu's `latq_*`) without
  editing the RTL — the entry was refused (#9215) and the latch stayed
  unmapped. With `invert_enable: true` the generated `techmap` rule feeds the
  primitive's enable through a Yosys `$_NOT_`, which the later `abc -liberty`
  maps onto a library inverter: one `$_DLATCH_N_` against
  `gf180mcu_fd_sc_mcu7t5v0__latq_1` now yields `latq_1` ×1, `clkinv_1` ×1 and
  library cells only, with `structural.latches: 0` and the enable phase
  preserved (the latch's `E` is driven by the inverter of the original enable
  net). The polarity guard is inverted with the flag — `negative` +
  `invert_enable` must name an active-high latch, and a same-polarity cell is
  refused naming the entry, cell and actual polarity — the #9245 pin checks
  are unchanged, and a non-boolean flag is an error. The response's
  `latch_map.mapped` echoes `invert_enable: true`; omitted or `false`, the
  rule file and response are byte-identical to before. The #9215 refusal
  message now names `invert_enable` as the route onto a single-polarity
  library.
