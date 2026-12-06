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
  is a row. `num` defaults to the site count. Explicit sites may span up to
  4,096 grid positions including vacancies. The bank reserves at least 1.34 µm
  of routing space and uses a minimum and default Via4 pitch of 0.76 µm.
  Each FuseTop must cover at least 25 µm² and enclose its Via4 cuts.
  Native GF180D MIM-B, MetalTop and Via4 checks reported zero markers on the
  row and sparse fixtures. Curated extraction connects every unit between the
  two reported terminals.
