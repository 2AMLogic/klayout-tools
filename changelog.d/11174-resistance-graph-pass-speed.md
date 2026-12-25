- **`--resistance-graph` finishes far sooner on large and many-terminal nets**
  (#11174). A port or landing now looks only at the mesh pieces around it,
  instead of every piece of the polygon it lands on, and the graph built is
  unchanged. The terminal matrix factorises each net once and answers every
  injection from that factorisation, instead of running one iterative solve per
  terminal from zero. Resistances match the previous ones to solver tolerance.
  `klt power` is unchanged.
