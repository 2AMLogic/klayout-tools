- **`klt pdk stackup` reports each PDK variant's own BEOL instead of one
  table per family** (#10063; additive -- **no** `schema_version` bump).
  `sky130B` now reports its `-DRERAM` stack (magic `height v1 1.7361 0.565`:
  a 0.565 um `via`, and `met2`-`met5`/`via2`-`via4` lifted +0.295 um, `met5`
  at 5.6661 um, passivation top at 7.5261 um) instead of `sky130A`'s
  elevations, and `gf180mcuA`/`gf180mcuB` report 3 and 4 metals instead of
  the five-metal `gf180mcuD` table -- so `klt mom`'s `stackup_from_pdk`
  rejects `met4`/`met5` on them and `klt em`'s layout path no longer picks
  up shapes on levels a variant does not have. Each of the six curated
  variants (`sky130A`/`sky130B`, `gf180mcuA`-`gf180mcuD`) has its own table
  transcribed from its own `libs.tech/magic/<variant>.tech` (open_pdks
  `f6eeac7`), and the curated geometry and the live tech-LEF overlay always
  come from the same resolved variant. A same-family name without a table
  of its own -- an install literally named `sky130` or `gf180mcu`, or a
  future `sky130C` -- keeps the family default (`sky130A`/`gf180mcuD`
  geometry, byte-for-byte as before) and a new `warnings` entry says so. A
  bare `sky130`/`gf180mcu` selector still requires an install with exactly
  that name (`PdkNotFoundError` otherwise, including against a root holding
  only suffixed variants); selector precedence (`--pdk`, then `$PDK`, then
  the first sorted variant at the first matching root) is unchanged.
  gf180mcu's top metal shows the largest magic-vs-tech-LEF thickness spread
  (`gf180mcuA`: curated 0.55 vs LEF 3.035 um), reported through the existing
  `curated_thickness_um` / `lef_thickness_um` mismatch warning in both
  `--thickness` modes. See [`docs/cli/pdk.md`](docs/cli/pdk.md) "Variant
  resolution".
