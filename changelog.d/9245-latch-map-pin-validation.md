- **`klt synthesize` refuses a `latch_map` entry whose pin names the Liberty
  rejects** (#9245). The cell and polarity checks (#9215) said nothing about
  the entry's `enable`, `data` and `q`, so on `sky130_fd_sc_hd__dlxtn_1` an
  entry naming pins the cell does not have (`NOT_A_PIN`, `ALSO_NOT`, `NOPE`)
  exited `0` with `latch_map.validated: true` and dropped the latch, leaving
  its output wire undriven, and one swapping two real pins (`enable: "D",
  data: "GATE_N"`) wired the clock to the data input. When the resolved
  liberty declares the cell's pins, an unknown pin name, an `enable` or `data`
  that is not the pin the cell's `latch` `enable`/`data_in` names, or a `q`
  whose declared direction is not `output`, now exits `1` with an error naming
  the request field, the supplied pin and the cell, before any techmap is
  written or Yosys runs. A cell with no `pin` groups, a compound or missing
  `enable`/`data_in`, latch groups that disagree, or a `q` pin with no
  declared direction is accepted as before; `latch_map.validated` is
  unchanged.
