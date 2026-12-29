- **`klt place-and-route` accepts `klt sta`'s boundary data constraints**
  (#11785). `request.constraints.input_transition_ns`/`input_transitions`,
  `driving_cell`/`driving_cells` and `output_load_pf`/`output_loads` were
  unknown fields, so a block with a specified boundary load was placed and
  repaired without it. Every stage, corner sweep, `post_route_spef` and
  `--eco` session now applies them before it places, repairs or times, and the
  response echoes the ones given. A scalar is the default for the ports its
  map leaves out; no declared clock port takes an input default. With
  `macro_views`, `lib` is then written by a session that does not apply them,
  so a parent does not count the load or driver twice. Requests without the
  fields generate the same Tcl as before. A batch runner older than this
  release rejects them.
