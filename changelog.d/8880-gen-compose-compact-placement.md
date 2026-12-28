- **`klt gen-compose` gains a fourth `placement.strategy`, `"compact"`** (#8880, 2026-12-04, additive —
  `schema_version` unchanged): mixed-size blocks are stacked into columns from their oriented
  footprints and the shared `placement.spacing_um`, with no caller-declared origins. Each block in
  `placement.order` goes to the first column with vertical room for it (the tallest footprint is
  the column height); columns are spaced by their widest block plus the gap. For the issue's A/B/T
  fixture (60 x 36, 60 x 36 and 40 x 80 µm at 4 µm) a `"row"` occupies 168 x 80 µm and `"compact"`
  fits 104 x 80 µm — the outline the hand-written `"explicit"` placement reaches. The placement is
  deterministic, every pair of footprints is at least `spacing_um` apart on one axis, and the
  reported `blocks[].offset_um` replay exactly as `"explicit"` `origins_um` (same placed boxes,
  instance transforms and routed endpoints). `drc_hints.min_spacing_um` reports the gap under
  `"compact"` as it does under `"row"`. Placement and strict validation measure library-cell
  footprints on the composed grid so hierarchical rotations retain the requested clearance.
