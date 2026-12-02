- **`klt socket-check` reports an unhashable `direction`/`use` and an oversized
  integer as the error envelope, not a traceback** (#8636, 2026-12-02): a JSON
  array or object for `pins[].direction` / `pins[].use` raised `TypeError` from
  the frozenset membership test, and an integer literal beyond float range
  (about 400 digits) in `outline.x0`/`y0`/`x1`/`y1`, `pins[].x`/`y`/
  `tolerance_um`, `budgets[].value` or `power_ports.edge_band_um` raised
  `OverflowError` from `float()`. Both now raise `SocketCheckError`, so the
  verb emits the standard error envelope (`error.command == "socket-check"`)
  with exit code 1 and an empty stdout. The enum values take the existing
  `must be one of: ...` diagnostic and each number its field's usual
  `must be a number` wording. Check order is unchanged (conversion still runs
  after every other field check), so no previously accepted descriptor changes
  verdict or normalised output. Non-finite float inputs and the pin
  `width_um`/`height_um` metadata pass-through are untouched; no
  `schema_version` bump.
