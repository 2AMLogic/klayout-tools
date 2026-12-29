- **`klt extract --resistance-graph` solves a net with many vias in the time
  of its factorisation again** (#11173, no report change). The sheet/per-cut
  split of #11573 kept both ends of every cut for elimination last. Kept
  nodes end up joined through the fill, so that block is dense and its
  elimination cost the cube of the via count: on two plates joined by an
  `N x N` via lattice with three terminals the solve took 0.4, 14, 199 and
  1226 CPU seconds at `N = 10, 20, 30, 40`, against 0.3, 0.4, 2.3 and 5.5
  with the split disabled. The cut ends are now read from a factorisation
  that stores every column and eliminates them with the rest of the net:
  0.4, 0.5, 2.5 and 6.3 CPU seconds, with exactly the elimination work of
  the lattice without a split. The trade-off is memory, now proportional to
  the fill (19 to 34 entries per node on that lattice) rather than to the
  square of the kept count: a net with a handful of vias holds a little more
  (103 MB against 93 at `N = 10`), a net with thousands holds far less (211
  MB against 1020 at `N = 40`). `pair_resistance_ohm`,
  `pair_sheet_resistance_ohm` and `pair_cut_resistance_ohm` are unchanged to
  rounding, with the same `null` placement.
