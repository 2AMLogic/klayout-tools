- **`klt gen cap_array` draws a separate-plate `connect: "parallel"` bank on
  `gf180mcuD` and takes `sites`** (issue #8882, additive — `schema_version`
  unchanged): each unit keeps its own `Metal4` bottom plate (the DRM caps one
  connected MiM bottom plate at 10,000 um^2, MIMTM.8b/MIMTM.11, and forbids
  `Via3` on it, MIMTM.10) and the units are tied on `Metal5` -- a strap over
  every `FuseTop` plate into a `C_TOP` trunk, and one `Via4` in each plate's
  south ring under a `C_BOT` tab -- reported as exactly `C_BOT`/`C_TOP`, both
  on `Metal5` `81/0`. New `sites` param (`[column, row]` pairs) places the
  units on a grid at `unit plate + effective spacing` per axis and leaves the
  other sites vacant, each reported in `navigable_regions`; without it the bank
  is a row. `num` defaults to the site count. `klt drc --deck gf180mcu` is
  clean and `klt extract` returns one `cap_mim_2f0_m4m5_noshield` per unit
  across the same two nets (curated deck only; the foundry signoff deck is
  unverified). Other gf180mcu variants, a unit plate over 10,000 um^2, and
  `sites` with `connect: "independent"`, `stack: 2` or another PDK are
  rejected. sky130 and independent output are unchanged.
