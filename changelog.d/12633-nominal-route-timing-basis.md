- **`klt place-and-route`: nominal route timing matches a nominal-only corner
  sweep** (issue #12633). After antenna repair, the `route` stage estimated
  wires from in-memory routes that no longer reached every pin, so some nets
  were timed without their wire and `worst_slack_ns`, `nominal_hold_slack_ns`
  and `fmax_mhz` could disagree with the sweep (by 21 ps of setup slack on the
  test design). The stage now estimates from the route guides saved in its
  checkpoint, as the sweep does. Total negative slack, violation counts, clock
  skew and power at `route` move to the same basis. Routing output is unchanged.
  The `route` script changed, so `--resume` runs that stage again for an older
  run.
