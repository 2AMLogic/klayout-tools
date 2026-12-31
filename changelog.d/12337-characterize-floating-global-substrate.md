- **`klt characterize` no longer lets instances couple through a floating
  global substrate node** (#12337): a `.GLOBAL` node held only by the 1 Tohm DC
  anchor `klt extract --parasitics` writes is now tied to ground with a 0 V
  source in every generated deck, and listed in
  `simulation.tied_global_nodes`. Leakage, energy and timing of such netlists
  change. A global node held only through some other resistance, or through
  none, is left as written and reported in `warnings`
  (`floating_global_node`) and on stderr. Netlists that already drive the node,
  or declare no `.GLOBAL`, are unaffected.
