- **`klt draw` refuses coordinates outside the signed 32-bit database-unit range** (#10296).
  A finite coordinate in `shape[i].rect_um`, `shape[i].polygon_um[j]`,
  `shape[i].array.pitch_um`, `label[i].at_um` or `erase_um[i].rect_um` whose
  rounded database unit falls outside `-2147483648` to `2147483647` now
  produces a single JSON error envelope naming the field and exits with
  status 1, before any geometry is built. Previously such a coordinate
  escaped as an uncaught `TypeError`, `RuntimeError` or `OverflowError`
  traceback. An `array` whose instance offsets or placed geometry would
  leave that range is refused naming `shape[i].array`; it used to wrap
  silently in the written stream. An erase window is held to the tighter
  range its region boolean supports (edges from `-2147483647` to
  `2147483646`, axis span at most `2147483647`); a window ending on
  `2147483.647` at the default unit used to hang. Both int32 boundary values
  remain accepted for ordinary geometry and labels. `schema_version` stays
  at 1.
