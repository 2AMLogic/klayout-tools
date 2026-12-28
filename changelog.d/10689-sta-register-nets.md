- **`klt sta` path records name the net on the register at each end** (#10689;
  additive, `schema_version` unchanged). `startpoint_register_net` and
  `endpoint_register_net` are on `worst_setup_path`, `worst_hold_path` and
  every record in `worst_paths_by_group`, `violating_endpoints`, `port_paths`
  and `instance_paths`, in both input modes and in each `corners[]` entry. A
  path from `_16_/Q` now also reads `stage_a[0]`, and an endpoint at `D`,
  `RESET_B` or `SET_B` names the same net as a startpoint on that register.
  The fields are `null` for ports, for cells that are not registers, and where
  no single output net applies. The value is the netlist's net name, which
  differs from the RTL name when the register leaves its module, drives a
  flattened output port or drives an inserted output buffer. Existing fields
  keep their names and values.
