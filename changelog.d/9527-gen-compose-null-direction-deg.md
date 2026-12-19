- **`klt gen-compose` reads a promoted port's `direction_deg: null` as a port that states no
  facing side, so a parent can wire it** (#9527).
  A response reports `direction_deg: null` for every port promoted from one that has no facing
  side (each one `ports_from_labels` derives), but the level above defaulted only a missing
  key to east and raised on `null`: a parent that named such a port in `connectivity[]` exited
  `1` with a `TypeError` traceback instead of a JSON envelope, in the manufacturing-grid snap,
  then in the two-pin router, then in the same-block pad-crossing check. The `null` is now
  dropped once, when the `generator_report` is read, so it behaves exactly like an absent
  field at every reader and the parent composes as it does when the port states `direction_deg:
  0`. A stated direction is unchanged and the response below still reports `null` (the missing
  facing side itself is #9525). A `generator_report` port whose `direction_deg` is neither
  `null` nor a finite number (for example `"east"`) is now an application error (exit `1`)
  naming the port, where it was a traceback. Requests whose reports state no `null` produce
  byte-identical output.
