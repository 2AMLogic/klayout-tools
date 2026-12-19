- **The macro-packing search refines floorplans across flexible group
  boundaries** (#9985, Phase 3 of #8890). A footprint in a case manifest may
  declare `flexible: true`: the group is then placed and judged by the leaves of
  the rectangle it takes, so adjacent groups interlock where a straight cut
  cannot, and groups may trade leaves through their variants as long as every
  selection holds each leaf exactly once, so a fixed analog group's blocks are
  never taken. `scripts/verify_macro_packing.py` reads a flexible group leaf by
  leaf under its rectangle's orientation, reports `duplicate_leaf`,
  `missing_leaf` and `unknown_variant`, and accepts an optional trailing
  `variant` column in a placement CSV, which the search writes for a case with
  variants so that two rectangles of one size stay distinguishable. The
  free-space placer and its slide compaction moved to
  `scripts/macro_packing_refine.py` and place a flexible group as one rigid
  pattern. `scripts/benchmark_macro_packing.py --hierarchy` compares flat,
  fixed-hierarchy and flexible-hierarchy searches under one budget on the
  [interlock fixtures](benchmarks/macro-packing/interlock/README.md): the
  flexible groups hit 3 of 3 targets, the same groups sealed into rectangles
  1 of 3. A case without a flexible group searches exactly as before. See
  `benchmarks/macro-packing/interlock/README.md`.
