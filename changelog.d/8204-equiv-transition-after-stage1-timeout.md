- **`klt equiv`'s `yosys-sequential` engine still runs the register-transition
  proof after a stage-1 process timeout** (#8204, additive -- `schema_version`
  unchanged): on a large mapped pair stage 1 could spend the whole `timeout_s`
  before the transition check (issue #8185) got a chance, so a pair that check
  proves on its own in well under the budget ended `inconclusive`. The check
  now runs after a stage-1 timeout too, under its own full `timeout_s` (no new
  flag or request key; a timed-out stage 1 plus the check is at most about 2x
  the budget). A timed-out stage still supplies no evidence, so only a `proven`
  check yields `status: "equivalent"`, with the `error` `process_timeout`
  diagnostic retained first and `equiv_transition_proven` after it; `not_proven`,
  `unsupported` and `inconclusive` leave the run `inconclusive`, never
  `counterexample`, because stage 2 does not start on this path. The stage-1
  timeout message now says the stage supplies no evidence of equivalence rather
  than that the run's proof is inconclusive (code and severity unchanged; the
  combinational and stage-2 messages are untouched). The `partial: true` record
  a timeout leaves is still never adopted by `--resume`. The `transition_check`
  block gains `elapsed_s` (seconds the check took on every path), so a run's
  total can be split between its stages; like the envelope's `elapsed_s` it is
  excluded from the `--rerun` diff. See `docs/cli/equiv.md`, "Timeout and the
  inconclusive verdict".
