- **`klt place-and-route` with `post_route_spef: true` reads every `macros[].lib` in the `spef_sta` session** (#9322).
  The second OpenSTA session behind `spef_sta` — the one that reads the extracted SPEF
  and, with `post_route_sdf: true`, writes the SDF — loaded only the standard-cell
  liberty. Every stage script reloads each `request.macros[].lib` after its own
  `read_db`, but this session did not, so a hard macro was timed there as an untimed
  black box: no timing arc through the macro in `spef_sta`, and no `CELL` block for its
  instance in the SDF. The session now reads each `macros[].lib` resolved for the run's
  corner right after the standard-cell liberty, in request order, exactly as the stage
  scripts do. A request with no `macros`, or none declaring a `lib`, gets a
  byte-identical script, and a `lib` keyed for another corner fails with the same named
  error as before.
