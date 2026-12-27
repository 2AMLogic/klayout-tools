- **Internal placement compaction solver for subcell compaction** (#11306, part
  of #11292). `klayout_tools.placement_compaction.solve_compaction` proposes
  smaller child origins from the current placement and explicit constraints:
  per-axis orderings, per-footprint clearances, routing-channel floors, exact
  abutment, row or column alignment, symmetry groups, fixed offsets, declared
  containments, pins and obstacles, on the deck's manufacturing grid and in
  integer database units.
  The `compaction` extra provides the integer optimizer. Each X or Y pass
  minimizes the enclosing span; when the current placement breaks a
  constraint that no single-axis pass can repair, one joint X/Y solve decides
  whether a legal placement exists. The solver returns only candidates that keep
  every constraint and are smaller than the baseline, and reports an
  already-tight, rigid or infeasible placement as `no_candidate`. Geometry
  only: it neither routes nor writes a layout, and no `klt` verb calls it yet
  (#11307 wires it into layout-plan and gen-compose).
