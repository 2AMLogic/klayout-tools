- **`klt sta` constrains one edge of a path and names top-level ports in its
  exceptions** (#10036). `constraints.multicycle_paths[]` entries take, per
  side, `from_port` / `to_port` in place of `from` / `to` (resolved through
  `get_ports`) and an optional `from_edge` / `to_edge` (`"rise"` | `"fall"`),
  emitted as `-rise_from` / `-fall_from` / `-rise_to` / `-fall_to` on the
  applied pair and on the measured query, so the recorded gain is the
  selected edge's alone; `klt synthesize` and `klt place-and-route` accept
  the same keys. The new `constraints.false_path_edges` list of `{port,
  edge}` cuts only the paths one edge of a port launches and may name the
  clock port, which is what a clock-as-data sampler needs: the coincident
  sample stops violating while the opposite-edge check stays timed. Both
  fields are echoed only when given, a request using neither generates the
  previous Tcl byte for byte, and `klt sta` now accepts the `_comment`
  annotation like `klt synthesize` and `klt place-and-route`.
