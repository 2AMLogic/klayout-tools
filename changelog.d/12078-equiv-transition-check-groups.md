- **`klt equiv` (`yosys-sequential`) proves the register-transition check in
  groups when one query runs out of time** (#12078). One hard cone no longer
  hides every other bit: `transition_check` adds `proven` (register pairs,
  output bits and flip-flop input bits proven) and `unproven` (their labels),
  and the map fields are filled on every timeout path. `compared` now reads as
  what the comparison circuit asks, not what was proven. The verdict is still
  `proven` only when every bit is, within the same stage `timeout_s`.
