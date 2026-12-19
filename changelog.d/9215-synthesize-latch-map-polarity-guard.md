- **`klt synthesize` refuses a `latch_map` entry whose named cell is a latch of
  the wrong polarity** (#9215): `latch_map` substitutes pins 1:1 and never
  inverts the enable, so a `negative` entry naming an active-high-enable
  latch (or `positive` naming an active-low one) used to exit `0` with
  `structural.latches: 0` and `latch_map.validated: true` while the latch
  was transparent on the opposite clock phase. When the resolved liberty
  declares the cell's `latch` `enable` expression as a single pin
  (`"E"`, `"!GATE_N"`), a mismatched entry now exits `1` with an error naming
  the entry, the cell and the cell's actual polarity, and no
  `<top>_latch_map.v` is written. A cell whose polarity the liberty does not
  declare (no `latch` group, or a compound `enable`) is accepted unchecked, as
  before; `latch_map.validated` keeps meaning the cell-existence check ran.
