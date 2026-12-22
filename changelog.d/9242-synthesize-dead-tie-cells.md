- **`klt synthesize` removes tie cells that drive no load** (#9242). The
  generated script runs one `clean` after `hilomap`, emitted only for a
  `cell_library` with a tie-cell entry. `hilomap` gave every constant driver
  its own tie cell without looking for a load, and each `x` bit that
  `setundef -zero` resolves on a front-end leftover (an inlined `function`'s
  argument, local and result wires) became a tie cell nothing reads, counted
  in `instance_count` and `area_um2` like logic and reported with no warning.
  On the issue's 64-flop repro, 201 of 518 instances were such cells; 317
  remain. A tie cell that drives a pin is kept, one per constant bit, and no
  `x` literal reappears; one that drives an output-port bit is now written on
  the port bit itself instead of through an intermediate wire.
  `instance_count`, `area_um2`, `instance_counts_by_type` and
  `leakage_by_type_nw` therefore drop for a design that carried dead ties.
