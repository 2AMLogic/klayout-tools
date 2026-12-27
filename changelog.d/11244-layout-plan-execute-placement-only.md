- **`klt layout-plan execute` can place a plan without routing it** (#11244).
  `request.routing.enabled: false` generates and places every device group and
  derives `connectivity[]`, but draws no route, via or landing pad. Every derived
  net is reported in `nets[]` with its `pins[]`, `status: "unrouted"` and the
  reason `routing not requested`, and stays in `unrouted_nets[]`; that alone is
  no longer a partial success, so the exit code is `0` unless
  `unmapped_netlist_nets[]` is non-empty. The response gains `routing_enabled`
  (`false` for such a request) and each `device_groups[]` entry gains `ports[]`
  in composed-cell coordinates, with `orientation` and `offset_um` applied, so
  an external router lands on every `nets[].pins[]` `{block, port}` from the
  response alone. Every declared subcircuit port with a resolved device port is
  still labelled and reports `pins[].labelled: true`, including ports on
  multi-pin nets: `klt gen-compose` now labels a `pins[]` entry on a
  `connectivity[]`-wired port at that port under a declare-only request, where
  it used to report `labelled: false` and write no text. `routing.enabled: false`
  combined with any other `routing` key, or a non-boolean `enabled`, is an
  application error. With `enabled` omitted or `true`, routing and exit codes are
  unchanged.
