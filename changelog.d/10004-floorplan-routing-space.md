- **The macro-packing search models routing space and pin access** (#10004,
  Phase 4 of #8890, first increment). A case manifest may declare `routing`:
  `channels[]`, a clearance two named footprints keep for what runs between
  them; `corridors_nm`, named rectangles no footprint may cover, for rails and
  breakouts; and `access_nm`, the depth of the access window of every port that
  declares `access_sides`, the sides of its rectangle a router may reach it
  from. `scripts/verify_macro_packing.py` reports `channel`,
  `reserved_corridor` and `pin_access`, reading each window under its
  rectangle's first orientation as it reads a leaf, and counts corridor area
  in its infeasibility proof. The free-space placer and the slide keep the
  same rules, a variant assignment carries the declaration and its selected
  rectangle's pins, and `scripts/search_macro_packing.py` reports the best
  eight distinct legal placements as `candidates` for routed verification,
  geometry verdicts only. A case without `routing` searches exactly as
  before. See `benchmarks/macro-packing/space/README.md`.
