- **`klt synthesize --verify-equivalence --equiv-engine yosys-sequential`
  proves a design whose state machine Yosys re-encoded, through an FSM
  encoding map** (#10176; additive -- **no** `schema_version` bump on either
  command). `synth` recodes every state machine it detects (`fsm_recode`,
  `auto` to one-hot), so the netlist has another state register than the
  RTL and `klt equiv`'s register-correspondence engine, which pairs
  registers by name, could not prove it: the issue's three-state sequence
  detector reached `inconclusive` (3 gold, 4 gate registers) and a correct
  synthesis failed its own gate. The run now always passes `synth -encfile`,
  which records the recoding without changing the netlist (byte-identical
  output, measured on sky130A), and reports the file as
  `fsm_encoding_path` (`<top>_fsm.enc`, `null` when no state machine was
  recoded). Under `yosys-sequential` the gate names it as the request's new
  `fsm_encoding` field, and `klt equiv` passes it to `equiv_make -encfile`
  in stage 1 (every cut-point retry) and in the stage-2 rebuild; a mapped
  state register is never blacklisted. Two things the map makes necessary,
  both measured on the issue's own mutants: the stage-1 proof passes carry
  `-undef`, because Yosys's decoder turns a gate state that is not one of
  the mapped codes into an undefined value that a two-valued solver
  resolves to a valid code -- the same recipe without it proves the issue's
  two-hot mutant and a zero-hot one, which the engine now leaves
  `inconclusive`, never `equivalent`; and every map-based `equivalent`
  verdict passes a reset base case first (new `reset_check` block and
  `artifacts.reset_{design,script,log}_path`): with every asynchronous
  reset net held active, the re-encoded registers decode to the RTL's reset
  values one and two cycles in. A base case that fails or times out is
  `inconclusive` (`fsm_reset_mismatch`, `fsm_reset_inconclusive`); one that
  cannot be established -- no asynchronous reset, a reset net without a
  name, a flip-flop type whose reset is not read, a map matching no register
  -- is `unchecked` behind a `fsm_reset_unchecked` warning, and the
  induction's verdict stands. The map's contents are hashed into
  `provenance.input.aux_content_hash` and the stage-1 fingerprint, so an
  edited map invalidates a cached proof and drifts `--check`, and a resumed
  run re-proves the base case even when it adopts an `all_proven` record.
  A wrong map on a correct netlist stays `inconclusive`. A hierarchical
  design is not rewritten (`synth -encfile` names a submodule's bare signal)
  and stays unproven. Requests without a map are byte-identical to before.
  See `docs/cli/equiv.md`, "FSM encoding map".
