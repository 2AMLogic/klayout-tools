- `klt equiv` (`yosys-sequential`) takes `request.register_map`,
  `{gate_flip_flop: gold_flip_flop}`, for registers that keep no stable name,
  as after a flat standard-cell mapping: a flip-flop is named by its cell
  instance or by a net on its Q. The map is only a hint; the register-transition
  SAT proof must still succeed. An incomplete map with nameless registers now
  lists the flip-flops left to pair. Storage inverted on one side cannot be
  stated (#12115).
