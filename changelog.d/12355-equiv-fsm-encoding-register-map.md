- **`klt equiv` proves a re-encoded state machine in a netlist with generated
  names** (#12355). With both `request.fsm_encoding` and
  `request.register_map`, the `yosys-sequential` register-transition check
  re-encodes gold's state registers per the map, and `register_map` states
  which gate flip-flop holds each encoded bit (`"_20_": "state[0]"`). The
  reset base case is then run over the proven pairs. Such a request no longer
  makes Yosys's `equiv_make -encfile` crash on the missing `state` net.
