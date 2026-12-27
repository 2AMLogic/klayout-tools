- **`klt sta` reports the worst register-to-register setup and hold slack
  per corner** (#10952, the first of its two measurements; #10955; additive,
  `schema_version` unchanged). `constraints.report_reg_to_reg: true` adds
  `reg_to_reg` to the single-corner response and to every `corners[]`
  entry, in the shape of `worst_paths_by_group`: per path group, the worst
  setup-side and hold-side path among the paths that start and end at a
  register, each row labelled by its `check_type`. A hard macro counts when
  its Liberty has a clocked output arc; a path into a macro with only
  setup/hold arcs, or into a clock gate, is not reported. A path an input
  port launches or an output port captures is never a row, so the figure
  does not depend on assumed port budgets, except where time borrowed
  through a transparent latch carries an input delay into the latch's row.
  An asynchronous reset that a register launches is a `recovery` /
  `removal` row of its own, and a side with no path found is an empty list.
  The query runs in the main session, after `read_spef` and with the
  request's exceptions applied. A request without the field generates the
  previous Tcl byte for byte and an unchanged response. Measured on
  OpenROAD 26Q3-1510: with a 2 ns clock, a port path at 0.29875 ns was the
  session's worst setup path while the worst path between registers had
  1.52265 ns. See
  [`docs/cli/sta.md`](docs/cli/sta.md) "Register-to-register paths".
