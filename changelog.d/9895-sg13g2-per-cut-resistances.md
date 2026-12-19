- **`klt extract --resistance-graph` on `sg13g2` now solves inter-metal and
  MOS source/drain landings from the deck instead of falling back to the
  legacy series sum** (#9895; `schema_version` unchanged, no field added or
  removed): the `sg13g2` `PARASITICS` table curates the nominal per-cut
  resistances of IHP-Open-PDK v0.3.0's Magic extraction file -- `pc` 15 Ω,
  `alldiffcont` 17 Ω, `via1`–`via4` 9 Ω, `via5` (`TopVia1`) 2.2 Ω and `via6`
  (`TopVia2`) 1.1 Ω. A two-terminal net crossing a Via1 that reported
  `via_resistance_unknown` with `resistance_source: "legacy"` now reports
  `status: "ok"` and selects the graph value with the cut included, and
  `klt pex --resistance-graph` writes that value as the net's lumped R.
  `klt power --deck sg13g2` defaults a spec via's `resistance_ohm` from the
  same rows. `resistance_ohm`, `--resistance-graph-r-cut`, the
  `--resistance-graph-max-*` caps and the two-terminal selection rule are
  unchanged, and high-R and low-R cut corners are not curated.
