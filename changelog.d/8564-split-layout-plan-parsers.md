- refactor(layout_plan): move the `netlist`/`pdk`/`rows`/`abutment` request
  parsers into `layout_plan_fields.py` and the `device_groups[]` shape parsing
  and reference validation into a new `layout_plan_groups.py` leaf, leaving
  `layout_plan.py` under the 500-line limit with no file-size, complexity or
  type-baseline debt. No behaviour change: validation responses, error
  messages, exception classes and exit codes are identical, and
  `LayoutPlanError`, `LayoutPlanUsageError`, `exit_code_for`,
  `validate_layout_plan*` and `REQUEST_SCHEMA` are still imported from
  `klayout_tools.layout_plan` (#8564).
