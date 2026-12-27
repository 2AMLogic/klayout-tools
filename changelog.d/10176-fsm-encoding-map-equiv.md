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
  verdict passes a further check first (new `reset_check` block and
  `artifacts.reset_{design,script,log}_path`): the re-encoded value never
  contradicts the gate's register (`fsm_map_unfaithful` otherwise), and the
  pair corresponds from its start -- the gold design's external reset inputs
  held active (every other reset net proven implied by them, so no ordinary
  input is constrained), or without an asynchronous reset the declared
  initial values. A mismatch
  (`fsm_reset_mismatch`), no start at all -- neither an asynchronous reset
  nor an initial value, so a synchronous-reset-only state machine does not
  reach `equivalent` -- a reset that is not read, or a timeout
  (`fsm_reset_inconclusive`) is `inconclusive`, and so is a map that
  re-encoded no register.
  The map's contents are hashed into
  `provenance.input.aux_content_hash` and the stage-1 fingerprint, so an
  edited map invalidates a cached proof and drifts `--check`, and a resumed
  run re-proves the base case even when it adopts an `all_proven` record.
  Adding a map to a request drifts `--check` of a report proved without one,
  and a map that is not UTF-8 text is a request error.
  A wrong map on a correct netlist stays `inconclusive`.
  A map-based run compares at its start the same pairs stage 1 proved (its
  cut-point `-blacklist` included), and never reports `counterexample`:
  stage 2's all-zero start is not a corresponding one, so its trace is
  `inconclusive` (`fsm_counterexample_start_unverified`). A hierarchical
  design is not rewritten (`synth -encfile` names a submodule's bare signal)
  and stays unproven. Requests without a map are byte-identical to before.
  See `docs/cli/equiv.md`, "FSM encoding map".
