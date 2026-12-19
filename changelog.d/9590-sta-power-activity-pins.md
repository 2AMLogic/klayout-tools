- **`klt sta` takes per-pin switching activity, `constraints.power_activity_pins`**
  (#9590, 2026-12-09; `klt sta` `schema_version` unchanged, additive request
  field and additive `power_basis` fields): a caller holding per-net toggle data
  from gate-level simulation could only collapse it to one global
  `constraints.power_activity` pair, which misstates clock versus quiet nets and
  left `estimated_power_mw` unfalsifiable. The new field is a non-empty list of
  `{pins: [<instance/PIN>, ...], activity?, duty?}` entries (at least one number,
  same bounds as the global pair); each entry emits one `set_power_activity -pins`
  before `report_power_metric` in every analyzed corner, `def` and `verilog` mode.
  Omitted, the generated script and every number are unchanged. `power_basis`
  reports `activity_source: "pins"` and an additive `pin_overrides`
  (`{count, pins}`); the key is absent without the field. Two engine behaviors
  measured on the pinned OpenROAD 26Q3-1510 shape the contract: (1) OpenSTA
  ignores every `-pins` activity once a `-global` pair is set, in either order,
  so `power_activity` and `power_activity_pins` are **mutually exclusive** (a
  request error) rather than a global fallback under per-pin overrides; (2)
  `-pins` only *warns* (`STA-0363`) about a name it cannot resolve and rejects a
  top-level port, so each pin is checked against the loaded design inside the
  session and an unresolved one fails the request naming every such pin, instead
  of reporting a figure that silently lacks the override. `klt place-and-route`
  does not accept the field. Pinned by a real-engine test (a busy group raises
  and a quiet group lowers `estimated_power_mw` against the engine default) and a
  real-engine rejection test for a port and an unknown pin.
