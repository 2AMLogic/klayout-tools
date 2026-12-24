- **`klt sta` reports the slack of a named startpoint to a named endpoint**
  (#10679). `report_ports`, `report_instances` and `violating_endpoints` each
  keep the worst path per port, instance side or endpoint, so a path that is
  worse than its neighbours at neither end was in no field, and reading it
  meant declaring a `multicycle_paths` exception. The new request field
  `constraints.report_paths` takes a list of selections with the
  `multicycle_paths` selector keys (`from` or `from_port`, `to` or `to_port`,
  optional `through`, `from_edge`, `to_edge`) and no `setup`/`hold`; each
  corner then carries `selected_paths`, one record per entry with its worst
  `setup` and `hold` path in the `worst_*_path` shape, register nets (#10689)
  included. The query is read-only:
  it applies no exception, adds no engine session and leaves the rest of the
  report as it was. Slacks are measured after `read_spef` with the requested
  exceptions applied. A selection with no timed path is `no_paths`, never the
  global worst; a selector that matches nothing or names an unclocked register
  is a request error naming the entry. Requests without the field generate the
  previous Tcl byte for byte, as do existing `multicycle_paths` requests.
