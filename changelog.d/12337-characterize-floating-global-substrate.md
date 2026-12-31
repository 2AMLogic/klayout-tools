- **`klt characterize` no longer lets instances couple through a floating
  global substrate node** (#12337): a `.GLOBAL` node held only by the 1 Tohm DC
  anchor `klt extract --parasitics` writes is now tied to ground with a 0 V
  source in every generated deck, and listed in
  `simulation.tied_global_nodes`. Leakage, energy and timing of such netlists
  change. This includes extracted NMOS bodies on a ground substrate. For a
  resistive, uncertain or missing bias, the deck preserves the connections
  and reports the reason in `warnings` (`floating_global_node`) and on stderr.
