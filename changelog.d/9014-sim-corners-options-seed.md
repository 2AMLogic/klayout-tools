- **`klt sim` `corners.options` accepts `seed`, so a client that owns its
  Monte Carlo sample-seed formula can send a binding point's samples as one
  request** (issue #9014, additive — `klt sim` `schema_version` unchanged):
  the solver-option axis refused the name, and the native `monte_carlo` block
  derives every unit's seed itself, so such a client was left with one
  request — on the batch backend, one job — per sample.
  `{"corners": {"options": {"seed": [101, 202, 303]}}}` is now three corners
  whose decks each carry `.options seed=<value>` ahead of the `.include`d
  body, with ids `…/options:seed=101` etc., zipped by index with any other
  option column like the existing names. A `seed` must be an integer from 1
  through 2147483647 inclusive; anything else is a `SimError` naming
  `corners.options.seed` before any corner runs — `0` included, because
  ngspice skips an `.options seed=` outside that range (measured on
  ngspice-47) and the corner would otherwise echo a seed it did not run
  with. `corners.options.seed` together with `monte_carlo` is refused the
  same way, naming both fields: the Monte Carlo deck writes its own seed
  card first, and that is the one ngspice honors. Other option names still
  accept any finite number. **The batch/remote runner image must carry this
  change before a batch run can use the axis**; an older runner refuses the
  name with its allow-list error before any simulation, so nothing is
  silently dropped. See `docs/cli/sim.md`.
