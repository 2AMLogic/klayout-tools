- **`klt socket-check` refuses a non-finite number in the socket descriptor
  instead of crashing or echoing invalid JSON** (#8657, 2026-12-02): Python's
  JSON reader accepts the non-standard `Infinity` / `-Infinity` / `NaN` tokens,
  and the descriptor validators let them through. A non-finite
  `outline.x0/y0/x1/y1`, `pins[].x/y/tolerance_um` escaped as a raw
  `OverflowError` / `ValueError` traceback with no error envelope, while a
  non-finite `budgets[].value` or `power_ports.edge_band_um` was accepted and
  echoed into the report as a non-standard `Infinity` / `NaN` token. Every
  numeric descriptor field (including `pins[].width_um` / `height_um`) and the
  `--edge-band-um` override now refuse a non-finite value -- and an integer too
  large for a float -- with a `SocketCheckError` naming the field, so
  `--format json` emits the standard error envelope (`error.command ==
  "socket-check"`), exit `1`, empty stdout. `klt lef-abstract` loads the same
  descriptor and surfaces the same message through its own error. **Behaviour
  change:** a hand-written descriptor that currently loads with `inf` in
  `budgets[].value` or `power_ports.edge_band_um` is now refused. Finite
  descriptors are unaffected, `docs/schemas/socket.schema.json` is unchanged
  (JSON Schema `number` already excludes the tokens) and `schema_version` is
  not bumped.
