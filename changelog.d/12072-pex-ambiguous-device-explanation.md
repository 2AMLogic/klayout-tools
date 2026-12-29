- **`klt pex` says why a terminal is `ambiguous_device`** (#12072). On the
  merged runset leg, each such `unmapped_terminals[]` row now carries
  `ambiguity`: the device groups on each side that the join could not tell
  apart, a `cause` (`multiple_partner_groups`, `group_size_mismatch` or
  `group_not_whole`) and the `unverified_nets[]` that could not check them
  against each other. Pairing rules and the written netlist are unchanged.
