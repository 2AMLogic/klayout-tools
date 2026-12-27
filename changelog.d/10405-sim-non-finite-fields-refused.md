- **`klt sim` refuses a non-finite number in more of its numeric request
  fields before anything starts** (#10405, the follow-up to #10355). The
  request loader accepts the `NaN`, `Infinity` and `-Infinity` literals bare,
  and the fields listed here let them through: `--dry-run` reported
  `status: "valid"`, a run echoed the bare token into a report a strict JSON
  parser rejects, and a `NaN` `options.timeout_s` ended a corner run with a
  Python traceback instead of the error envelope. Each now raises `SimError`
  (exit 1) naming the field and the value, for example
  `options.timeout_s must be finite (got nan)`, under `--dry-run` too (a
  standalone command-list request takes no `--dry-run`):
  - each `corners.supply_v` and `corners.temperature_c` entry, and each
    `corners.units[]` record's `supply_v` values and `temperature_c`;
  - `options.timeout_s` and `options.wall_clock_budget_s` of a corner request;
  - `measurements[].k_sigma`, `monte_carlo.k_sigma` and
    `monte_carlo.injected_scale`;
  - `options.timeout_s` and `decks[].timeout_s` of a deck-list request, and
    `options.timeout_s` and `commands[].timeout_s` of a command-list request,
    refused before the first command starts;
  - `remote.max_hourly_cost_usd`, `remote.ssh_ready_timeout_s` and
    `remote.ssh_timeout_s`, in every request mode and on every backend. A
    `NaN` cost ceiling compared false against every estimate, so the check
    made before launch refused nothing, and a `NaN` readiness timeout gave
    the SSH wait a deadline it never reached;
  - the engine timeout `klt sim --op-lint` runs under (`op_lint.timeout_s`,
    else `options.timeout_s`), where `NaN` or `Infinity` ended in a Python
    traceback.

  A `--batch-set` checks these at its preflight: one refused member fails the
  set with `batch_set_preflight_failed` before any member is submitted.

  An integer too large to convert to a float is refused like the literals.
  Finite values are handled as before, `0` included for either `k_sigma` and
  for `injected_scale`. `-Infinity` was already refused by the range rule of
  some of these fields; it now gets the same "must be finite" wording as the
  other two. The corner check lives in the shared corner expansion, so the
  verbs that expand a request's corners through it (`klt corner-matrix`,
  `klt sim-plan`, `klt size` and `klt sim --op-lint`) wrap the same refusal in
  their own error instead of accepting a non-finite supply or temperature.

  This is a list of fields, not a rule for every number in a request.
  `corners.variants[].sources` still accepts the literals (#10430), and a
  `--dry-run` on a host without batch fleet configuration does not parse
  `batch.poll_interval_s` or `batch.poll_timeout_s`, which are refused when
  the batch configuration resolves. Docs: `docs/cli/sim.md`'s "Non-finite
  numbers" section.
