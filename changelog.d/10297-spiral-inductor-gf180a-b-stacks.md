- **`klt gen spiral_inductor` names metal levels in the resolved variant's own
  stack** (#10297, behaviour change -- no `schema_version` bump, no JSON field
  added or renamed). The default winding (`winding_metal` 0) is now the top
  metal of the variant's stack instead of the top of the family ladder. On
  gf180mcuB (4LM) the default request draws on Metal4 over a Metal3 underpass
  through Via3; it used to fail with `could not describe layout:` and an empty
  detail, because it resolved to a Metal5 that stack does not have. A level
  the stack lacks (`winding_metal` 4 on gf180mcuA, 5 on gf180mcuB) is rejected
  naming the variant and its stack, `gf180mcuA's 3-metal stack (Metal1..Metal3,
  levels 1..3)`, and writes no GDS. gf180mcuA's default winding is refused
  rather than drawn: its Metal3 is that variant's thick 30K MetalTop, whose
  native `MT30.*` rules (`MT30.1a` 1.8 µm width, `MT30.2` 1.8 µm spacing, the
  `MT30.5`/`MT30.6` via enclosure and `MT30.8`'s 2 × 2 via array) the curated
  deck does not carry, so neither the generator nor `klt drc` can hold a
  winding there to them. A Metal3 winding was judged only against the
  ordinary `metal3` rules, so a 1.79 µm width or a 0.28 µm spacing on it was
  accepted and written. The refusal names the pair to use instead:
  `winding_metal` 2 with `underpass_metal` 1 (Metal2 over Metal1), which is
  DRC-clean under the curated deck. Accepted requests on sky130, sg13g2,
  sg13cmos5l, gf180mcuC and gf180mcuD are unchanged; only the text of an
  adjacency refusal changes, to name the variant's stack. See
  `docs/cli/gen.md`.
