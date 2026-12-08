- **`klt render` takes `--preset showcase --pdk <deck>`** (#9383, 2026-12-08):
  a built-in layer-properties palette per open-PDK deck (`sky130`,
  `gf180mcu`, `ihp-sg13g2`), shipped as package data and loaded through the
  `--lyp` path, so a community-shareable top-level image needs no
  hand-written palette. `showcase` gives a distinct I/O padring, core
  substrate and metal stack, with the deck's marker layers (`*/5`, `*/10`,
  `*/222` and `*_MK` where the deck has them, plus its area and device
  markers) `visible=false`: they are left out of `overview.png` and get no
  per-layer PNG even when `--layers` selects them. Layer numbers were
  cross-checked against open_pdks 1.0.605 and IHP-Open-PDK v0.3.0; the
  sources are cited in each `.lyp` header. `--preset` requires `--pdk`,
  excludes `--lyp`, and `--pdk` alone is an error, each exit `1` with a clean
  error. **Additive — `schema_version` unchanged:** the report gains `preset`
  and `pdk`, `null` when no preset was used. Documented in
  [`docs/cli/render.md`](docs/cli/render.md) ("Built-in palettes").
