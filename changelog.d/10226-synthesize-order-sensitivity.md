- **`klt synthesize --order-sensitivity N [--seed S]` reports the band
  `instance_count`/`area_um2` move over when only the order of the source's
  `reg` declarations changes** (#10226). The mapped instance count is a
  property of the design and of declaration order: permuting only the
  module-level single-line `reg` declarations — the same multiset of lines,
  every variant elaborating, the netlist handed to ABC identical by every
  `stat` figure after `synth -noabc` — moves it by several percent in both
  directions, so a difference of a few tens of cells between two versions of
  an RTL file could not be told apart, on single runs, from an ordering
  artifact. The flag re-runs the run's own mapping on `N` seeded
  permutations of the eligible declarations (complete single-line `reg`
  declarations with no initializer, outside comments and conditionals; only
  those lines move, every variant the same multiset as the source) and adds
  a `sensitivity` block with `min`/`median`/`max` of both figures over the
  permutations, the as-written run as the control beside them, and one row
  per variant. A variant Yosys rejects is listed with the engine's message
  and excluded from the band, never dropped. The top-level figures stay the
  as-written run's, the permutations are a pure function of the seed
  (default `0`), and without the flag the response is unchanged.
  `--check --rerun` does not replay the measurement and does not compare a
  committed block; `--order-sensitivity` with `--check` is refused.
