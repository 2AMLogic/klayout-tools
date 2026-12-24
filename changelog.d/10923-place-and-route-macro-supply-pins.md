- **`klt place-and-route` wires hard-macro supply pins the pin table does not
  name, and counts the ones left unconnected** (#10923). The library's
  `add_global_connection` rules match only the platform's own pin names, so a
  macro with `VDDMAC`/`VSSMAC` supplies kept them through `global_connect`
  and `pdngen` while the run reported the preset as applied.
  `request.power.global_connections[]` now adds rules (`net_role`,
  `pin_pattern`, optional `inst_pattern`) after the preset or
  `library.power_pins` table without restating it, and the response echoes
  them as `power.global_connections`. A probe behind `pdngen` reports the
  instance supply pins with no net as `power.unconnected_supplies` (`count`,
  a bounded `sample`, `reason`; `null` when unmeasured, never a fabricated
  `0`) and a nonzero count adds a `warnings[]` entry.
  `power.require_connected_supplies: true` makes that count fail the
  floorplan stage naming the pins. A rule ties a pin to a net; it does not
  strap the macro.
