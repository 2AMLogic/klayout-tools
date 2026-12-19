- **`klt extract --deck sg13g2 --critical-net` now reports lateral coupling instead of an unconditional zero** (#9653, 2026-12-10).
  The sg13g2 deck curated no `PARASITICS.metal_sidewalls` coefficient, so the lateral (same-layer sidewall) pass that
  `--critical-net` exists to enable computed nothing on it: exit 0 with `lateral_levels: []` on every
  `parasitics.nets[].coupled[]` entry at any geometry. The deck now curates the seven `defaultsidewall` first-parameter
  rows (Metal1..TopMetal2, aF/µm ÷ 1000 → fF/µm) from IHP-Open-PDK's `ihp-sg13g2-extract.tech` at the deck's pinned
  commit, nominal corner, plus a lookback per level of 2× that level's own minimum-spacing rule (0.36, 0.42, 0.42,
  0.42, 0.42, 3.28 and 4.00 µm). `parasitics.lateral_coupling` reads `"computed"` instead of `"unmodelled"` for
  sg13g2, a same-layer pair within the lookback reports `facing_length_um × coefficient` with `lateral_levels`
  naming the level, and the "curates no lateral coupling coefficient" warning no longer fires for that deck.
  `sg13cmos5l` and `asap7` still curate none and are unchanged. The lateral pass runs only under `--critical-net`;
  every other run changes only in `provenance.deck.content_hash`, because the parasitics table moved out of
  `sg13g2.py` into the sibling module `sg13g2_parasitics.py` (the DRC rules themselves are untouched). Additive —
  **no** `schema_version` bump, no field added or renamed.
