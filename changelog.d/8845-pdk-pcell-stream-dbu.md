- **Fixed** (#8845, `klt gen --pdk-pcell`; additive — **no** `schema_version`
  bump, no field added or renamed): a vendor PCell generated for gf180mcu is
  now written at the family's required **stream** dbu `0.001` µm instead of
  its tech LEF's `0.0005` µm (`DATABASE MICRONS 2000`), exactly as the
  built-in generators have since #5721. The `--pdk-pcell` path still resolved
  the destination layout's dbu from the tech LEF alone, so every gf180mcu
  vendor PCell it wrote tripped the native DRC deck's whole-cell `DBU`
  marker (`rule_decks/geom.rb`: `extent.output('DBU', ...) if dbu != 0.001`).
  `dbu_um` now reports `0.001` for those cells and the GDS reopens at that
  unit with the vendor's 0.001-grid geometry unchanged; a family with no
  declared stream requirement (sky130 et al.) keeps its tech-LEF unit, and the
  `0.001` fallback when neither resolves is unchanged.
