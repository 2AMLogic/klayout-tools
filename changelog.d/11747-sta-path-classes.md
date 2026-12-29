- **`klt sta` reports timing coverage per path class** (#11747; additive,
  `schema_version` unchanged). `constraints.report_path_classes: true` adds
  `path_classes` to the single-corner response and to every `corners[]`
  entry: for register-to-register, input port to register data, input port
  to a recovery/removal pin and register to output port, plus everything
  outside those four classes, per side, the endpoints structurally
  reachable, the endpoints timed, the violating endpoint count and the worst
  path. A response whose input paths fail can now show that
  register-to-register hold was timed and passed, a class with fewer timed
  than reachable endpoints is one a `false_path_*` cut or an unconstrained
  pin left untimed, and a failure in a path no class describes (into a
  macro `all_registers` omits, or a clock-gating check) is disclosed under
  `outside_classes` rather than dropped. A failed query or a malformed
  block is `unavailable` with every count `null`, never a zero; a class
  with no member is zeros under `ok`. The queries run in the main session,
  after `read_spef` and with the request's exceptions applied. A request
  without the field generates the previous Tcl byte for byte and an
  unchanged response. Measured on OpenROAD 26Q3-1510. See
  [`docs/cli/sta.md`](docs/cli/sta.md) "Path classes".
