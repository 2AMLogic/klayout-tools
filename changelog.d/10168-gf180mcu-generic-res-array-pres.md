- **gf180mcu `res_array` `generic` clears the PDK runset's `PRES.*` and
  `PP.9`** (#10168): the `ppolyf_u` cell failed `PRES.1`, `PRES.5`, `PRES.6`
  and `PP.9` at every width, and `PRES.7` was hidden because `Pplus` never
  reached the contacted heads. `generic` now defaults `width_um` to `0.8` (the
  `PRES.1` minimum), draws `Pplus` `0.3` um past the whole unit, `SAB` `0.28` um
  past the poly across the width (still ending where the marked body does) and
  `0.66` um heads, so the contacts sit `0.22` um from the `SAB`. The default
  cell is therefore wider, longer and taller than before; the extracted `L`
  and `W` follow `length_um`/`width_um` as always. An explicit `width_um` below
  `0.8` is still drawn as requested and now adds a `warnings[]` entry naming
  `PRES.1`. `1k`/`2k`/`3k`, sky130, sg13g2 and sg13cmos5l output is unchanged.
  Against the native deck the default and folded cells report no `PRES.*`,
  `PP.9` or `SB.*` violation (see `docs/cli/gen.md`).
