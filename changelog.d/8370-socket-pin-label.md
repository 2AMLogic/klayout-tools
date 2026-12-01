- **`klt socket-check` matches a pin on an optional per-pin `label`** (#8370).
  `pins[].name` stays the published interface name -- what `klt lef-abstract`
  writes as `PIN <name>` and what every diagnostic reports -- while a new
  optional `pins[].label` names the physical text drawn in the layout, for a
  block whose internal labels are not its integrator-facing contract. The
  `pins` check and the `power_ports` facts (one shared matcher) look up
  `label` when given, else `name` as before; several pins may share one
  label, each told apart by its own position and layer. A violation's
  `expected` block gains a `label` entry only when one is declared, so a
  descriptor without `label` reports exactly what it always did. The
  schema (`klt.socket/1`, unchanged) accepts `label`; the CLI rejects a
  non-string or empty one.
