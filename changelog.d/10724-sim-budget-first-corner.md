- **`klt sim` always starts the first corner of a budgeted sweep** (#10724;
  bug fix, no `schema_version` bump). `options.wall_clock_budget_s` is
  checked once per dispatch slot, but both local schedulers applied the
  deadline to the first slot too, and the budget window opens before the
  sweep's own setup. A setup that outlasted a short budget, as on a loaded
  CI runner, reported every corner `budget_exceeded`, and `--resume` could
  never advance under such a budget. The deadline is now waived for the
  first corner only: it starts even when setup has used up the whole
  budget, every corner after it is still reported `budget_exceeded`, the
  orphan check still refuses that slot once the launcher has exited, with
  `resume` the corner that starts is the first one still to run, and a
  local `hosts > 1` run starts one corner per shard. `remote` and `batch`
  workers enforce the forwarded budget through the same loop.
