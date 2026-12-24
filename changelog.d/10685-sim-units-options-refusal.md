- **`klt sim` refuses `corners.options` beside `corners.units`** (#10685,
  validation tightened -- a request with both fields was accepted before; no
  JSON field is added, removed or renamed and there is no `schema_version`
  bump): the unit list was returned before the options axis was read, so the
  run applied none of the solver options and still reported `status: "pass"`,
  and nothing in the deck, the `corner_id` or the echoed `options` showed that
  the field had no effect. A nonempty `corners.options` beside `corners.units`
  is now a `SimError` naming both fields (`corners.units cannot be combined
  with corners.options: units are executed as given, not crossed; a solver
  setting shared by every unit goes in options.ngspice_options`), raised at
  validation on every backend, before any corner runs, as `corners.units`
  already gives beside `corners.process`, `supply_v`, `temperature_c` and
  `exclude`. An empty `options: {}` or `null` still expands as before. See
  `docs/cli/sim.md`, "Explicit unit list: `corners.units`".
