- **`klt lef-abstract` writes the GDS-to-LEF frame offset into `FOREIGN` and reports it as `frame_shift_um`** (#9153, 2026-12-06, additive — `schema_version` unchanged).
  A block whose GDS is not drawn with its lower-left corner at the origin has every
  emitted `PIN`/`OBS` coordinate shifted into a macro-local frame, but the `FOREIGN`
  statement — the LEF point that aligns a macro with its GDS cell — was hardcoded to
  `0 0`, so a DEF-to-GDS merge of a placed macro (KLayout's LEF/DEF reader, as `klt
  place-and-route` reads it) landed the block's drawn content `(x0, y0)` away from its
  `SIZE` box, silently. `FOREIGN` is now `<macro> <x0> <y0>` — the outline's
  lower-left corner on the layout's database-unit grid, formatted like every other LEF
  coordinate, so an outline at the origin reads `0.0000 0.0000` — and the JSON response
  gains `frame_shift_um: {x, y}` with the same two numbers. The `--no-layout` mode writes
  the same line and field from the descriptor `outline`. See `docs/cli/lef-abstract.md`.
