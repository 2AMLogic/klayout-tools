- **`klt sim` no longer lets a Monte Carlo sample reach ngspice with
  `.options seed=0`** (#9018): ngspice skips that card, so the sample ran on
  its process-id-seeded default stream and two runs of the same request
  disagreed while the report still echoed the seed. `monte_carlo.seed_mode
  "sequential"` now requires `1 <= seed` (was `0 <= seed`; `seed + n - 1 <
  2147483647` unchanged) and `seed: 0` there is refused before any corner
  runs with a `SimError` naming the range and `seed_mode "derived"`. In the
  default `derived` mode a `rndseed` that derives to `0` is folded to `1` —
  the only derivation that changes, so existing seeds and `resume`
  checkpoints are untouched, and `seed: 0` stays valid there as a base seed.
  `process_seed`/`mismatch_seed`, `derive_mc_seed` and `corners.options.seed`
  (#9014) are unchanged.
