- **The macro-packing search carries a child's physical variants through the floorplan
  hierarchy** (#9395, Phase 2 of #8890). A footprint in a case manifest may declare
  `variants[]`: further realizable rectangles, each with the `klt gen-compose` layout
  reference that realizes it, its allowed transforms, its pin geometry and its leaf
  occupancy. `scripts/search_macro_packing.py` visits every assignment of one variant
  per child under the same work limit and the same legality oracle, and records the
  selection as `variants` in its output; `--compose-request` writes a `klt
  gen-compose` request that replays it on the explicit placement path, and `pins`
  reports each top-level pin's composed position. A target hit outranks a smaller box
  that misses, since variants occupy different areas. A footprint without variants is
  one fixed rectangle and searches exactly as before, so a matched group stays atomic
  unless its author supplies alternatives; `scripts/verify_macro_packing.py` accepts a
  placement row at any declared rectangle and rejects every other size. The rectangle,
  port and variant model moved to `scripts/macro_packing_variants.py` to keep the
  loaders under the per-file size limit. See
  `benchmarks/macro-packing/variants/README.md`.
