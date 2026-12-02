- **`klt gen res_array` draws gf180mcu `rm4` resistors with `metal_level=4` on
  the 5LM variants** (#8363, 2026-12-02, no new parameter, `klt gen`
  `schema_version` unchanged). `metal_level=4` used to fail with "not a
  recognised metal-resistor level" on gf180mcu. On `gf180mcuC` (9K) and
  `gf180mcuD` (11K) it now draws a Metal4 (46/0) body under `metal4_res`
  (110/14) with fixed 0.26 µm Via4 cuts to Metal5 (81/0) landings, which
  `klt extract` reads back as `rm4` at 0.09 Ω/□ (0.36 Ω for a 4 × 1 µm body).
  The Metal5 landings are drawn at least 0.75 µm on both sides (native `MT.1`
  and `MT.4`, which the curated deck cannot check) and spaced at least 0.46 µm
  apart (`MT.2a`), widening a smaller `spacing_um` and its row pitch with a
  `drc_hints.notes` entry. Every landing edge sits on the 0.005 µm
  manufacturing grid. Column spacing rounds up to that grid. An off-grid
  body length or width raises an error before writing GDS, as does a length
  below 0.46 µm, because the two landings of one resistor are exactly
  `length_um` apart. Who is affected: `res_array` requests with
  `metal_level=4` on `gf180mcuA` (3LM) or `gf180mcuB` (4LM) now fail with a
  message naming the variant and the 5LM requirement, before any output file
  is written (on 4LM the same Metal4 strip extracts as `tm11k`: 0.24 Ω against
  0.54 Ω as `rm4` for one six-square strip). Level 5 on gf180mcu, and levels 0
  to 3 on every variant, keep their geometry and ports. One text change:
  `drc_hints.notes` entry for a widened `spacing_um` now names both families'
  rules ("sky130 met5.space.1, gf180mcu MT.2a"). See `docs/cli/gen.md`.
