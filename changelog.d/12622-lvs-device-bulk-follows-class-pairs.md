- **`klt lvs`: `reference.device_bulk` follows `options.device_class_pairs`** (#12622).
  `device_bulk` looked for a layout class with the same name as the reference
  class and ignored a declared pair, so a schematic's plain two-terminal
  `R1 a b 800k` card (class `RES`) could not be reconciled with a three-terminal
  deck resistor without editing the reference netlist: the request failed with
  `device class 'RES' not found in the layout netlist`. When a pair names the
  reference class, `device_bulk` now takes the bulk terminal from the paired
  layout class, so `device_bulk: {"RES": "GND"}` with
  `device_class_pairs: {"ppolyf_u": "RES"}` reaches `match`, and
  `--check --rerun` replays it. `device_bulk` stays keyed on the reference class
  name. A declared pair takes precedence over a layout class of the same name.
  Several layout classes paired with one reference class must declare the same
  terminal list; otherwise the request is an application error naming each
  class, whatever order the pairs are written in. With both options set, an
  unknown class name in `device_class_pairs` is now reported before any
  `device_bulk` error. A request that sets only one of the two options is
  unchanged, and no response field changes.
