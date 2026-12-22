- **`klt sim` refuses a non-finite number in its remaining numeric request
  fields before anything starts** (#10405, the follow-up to #10355). The
  request loader accepts the `NaN`, `Infinity` and `-Infinity` literals bare,
  and these fields let them through: `--dry-run` reported `status: "valid"`,
  a run echoed the bare token into a report a strict JSON parser rejects, and
  a `NaN` `options.timeout_s` ended a corner run with a Python traceback
  instead of the error envelope. Each now raises `SimError` (exit 1) naming
  the field and the value, for example
  `options.timeout_s must be finite (got nan)`, under `--dry-run` too:
  - each `corners.supply_v` and `corners.temperature_c` entry, and each
    `corners.units[]` record's `supply_v` values and `temperature_c`;
  - `options.timeout_s` and `options.wall_clock_budget_s` of a corner request;
  - `measurements[].k_sigma`, `monte_carlo.k_sigma` and
    `monte_carlo.injected_scale`;
  - `options.timeout_s` and `decks[].timeout_s` of a deck-list request, and
    `options.timeout_s` and `commands[].timeout_s` of a command-list request,
    refused before the first command starts.

  An integer too large to convert to a float is refused like the literals.
  Finite values are handled as before, `0` included for either `k_sigma` and
  for `injected_scale`. `-Infinity` was already refused by the range rule of
  some of these fields; it now gets the same "must be finite" wording as the
  other two. The corner check lives in the shared corner expansion, so the
  verbs that expand a request's corners through it (`klt corner-matrix`,
  `klt sim-plan`, `klt size` and `klt sim --op-lint`) wrap the same refusal in
  their own error instead of accepting a non-finite supply or temperature.
  Docs: `docs/cli/sim.md`'s "Non-finite numbers" section.
