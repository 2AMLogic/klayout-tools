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
  `0`) and a nonzero count adds a `warnings[]` entry. The same probe reports
  POWER pins on the ground net and GROUND pins on the power net as
  `power.crossed_supplies`, so a rule that wires a supply to the wrong rail
  does not read as connected. `power.require_connected_supplies: true` makes
  either count fail the floorplan stage naming the pins. A rule ties a pin to
  a net; it does not strap the macro.
