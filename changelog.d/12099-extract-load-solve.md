- **`klt extract --load-solve CASE.json` reports the DC node voltages of one net
  under a known current at each terminal** (#12099). It holds the named
  reference ports at their voltages, solves the one load vector over the
  resistance-graph mesh without building a pair matrix, and adds a
  `load_solve` block with per-terminal voltages and a current-conservation
  figure. Meshing a net with thousands of device terminals is also faster.
