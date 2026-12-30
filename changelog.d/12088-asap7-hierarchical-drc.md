- **The packaged ASAP7 DRC deck can run hierarchically** (#12088, additive).
  `klt drc --engine klayout --deck-file <asap7.drc> --deck-var
  execution_mode=hierarchical` turns on KLayout's deep mode. The default stays
  flat. Every packaged-deck report now carries `deck_execution` (`mode`,
  `requested_mode`, and for hierarchical runs `flat_rules`, the rules still
  evaluated flat). Layouts with magnified or non-90-degree placements are
  checked flat and say so (`fallback_reason`). Verdict and locations match
  flat mode on the tested layouts; counts differ. It is not a general
  speed-up: it can be far slower on hierarchies with many distinct cells.
