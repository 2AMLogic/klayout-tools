- **`klt equiv` proves a recoded design whose reset is synchronous**
  (#10270; additive -- **no** `schema_version` bump). A map-based run on the
  `"yosys-sequential"` engine (`request.fsm_encoding`, which `klt synthesize
  --verify-equivalence --equiv-engine yosys-sequential` supplies) anchors its
  verdict on a start: the gold design's asynchronous reset inputs held
  active, or the declared initial values of the re-encoded registers. A
  synchronous reset is a term of the next-state logic and neither named it,
  so a correct pair ended `inconclusive` with `fsm_reset_inconclusive`. The
  reset base case now searches for it among the primary inputs that reach
  the re-encoded registers within four flip-flops: with every clock of the
  pair ticked and one input held, it asks the solver whether any initial
  state leaves a mapped gold register undefined after one to four edges, and
  holds the first input that leaves none, at the fewest edges, through a
  window before the start it proves from. `reset_check.resets` names the
  input found (`{"rst_n": "0"}` for the sequence detector with its reset made
  synchronous). Whatever input passes is sound to hold, since the induction
  covers every later input from the state it drives both designs to; a reset
  that depends on another input, that is not a primary input, or that
  reaches the state machine later than four edges is not found and the run
  stays `inconclusive`; a gate resetting to a code the map does not list is
  refused, `fsm_reset_mismatch` when the base case is the stage that sees
  it. Every start, asynchronous and initial values
  included, is now also proven defined for every initial state by a second
  model query, where before one favorable assignment to an ordinary input
  could anchor it. The search's script and log sit beside the base case's
  own as `equiv_seq_reset_search.*`. See `docs/cli/equiv.md`, "Reset base
  case".
