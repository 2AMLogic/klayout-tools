- `klt equiv` (combinational `yosys` engine) no longer reports a vacuous
  `equivalent` when a side carries a module-qualified parameter override such as
  `{"leaf.INV": 1}`: each side is now elaborated before it is lowered, so
  inequivalent pairs yield a counterexample and a clocked design reaches the
  documented combinational-only scope error (#9770).
