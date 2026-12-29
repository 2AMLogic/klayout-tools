- **`cmos_row_router.route_row` negotiates the row between nets** (#11933).
  The lexical net order with history is replaced by negotiated congestion:
  each net routes alone, then every net is rerouted against the others'
  priced metal until none conflict, for at most 50 rounds. A net's tree that
  runs into a dead end is also grown again from its other terminals. The
  gf180mcu transmission-gate mux with its select inverter now routes. Routes
  of other rows can differ from before. `unroutable` for a conflict now names
  both nets and the place.
