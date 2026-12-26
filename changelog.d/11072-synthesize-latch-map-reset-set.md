- **`klt synthesize`'s `latch_map` maps latches with a reset or a set**
  (#11072) through four new keys, `positive_reset`, `negative_reset`,
  `positive_set` and `negative_set`. A latch with a reset or a set infers as
  `$_DLATCH_NP0_` and siblings, which the plain `positive`/`negative` keys
  did not match, so it stayed unmapped -- `structural.latches: 1`, exit `3`
  -- even where the library had the cell. An entry is the plain entry plus
  the cell's control pin (`reset` under a reset key, `set` under a set key)
  and takes the same `invert_enable`. One key covers both polarities of the
  primitive's control: the active level of the cell's control pin is read
  from the Liberty `clear`/`preset` as `q` sees it, and the generated rule
  wires the primitive's `R` straight through or through a `$_NOT_` that
  `abc -liberty` maps onto a library inverter, so no flag states it. The
  issue's reproducer, mapped with `negative_reset` onto gf180mcu's
  `latrnq_1` with `invert_enable: true`, now yields `latrnq_1` ×1 and two
  inverters, `structural.latches: 0` and exit `0`, with the latch transparent
  while `clk` is low and cleared while `rst` is high (verified against
  gf180mcu's Verilog models); a set latch maps onto `latsnq_1`. Refused with
  exit `1`, naming the request field: a reset key naming a set-only cell or
  the reverse, a cell with both controls (`latrsnq_1`, whose other pin would
  be left unconnected), a control the Liberty does not state as one pin, a
  `reset`/`set` that is not the cell's control pin, and a `q` whose function
  is not a single pin. A request using only `positive`/`negative` produces a
  byte-identical rule file.
