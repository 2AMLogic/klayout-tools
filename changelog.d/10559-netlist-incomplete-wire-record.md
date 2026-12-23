- **`klt netlist` fails on a wire record that lacks coordinates** (#10559).
  xschem drops a record such as `N 0 30 100 {lab=MID}`, which has three of its
  four coordinates, with `WARNING:  missing fields for WIRE object, ignoring`
  on stderr. The pins the wire joined came out on separate nets, the run
  reported `generated`, and `--check` reported `match` against that netlist.
  The run now exits `1` with `error.code: "incomplete_wire_record"` and writes
  nothing. `error.incomplete_wire_records` names each record klt located
  (`schematic`, `line`, `record`), in the top sheet or in a subcircuit's
  schematic. Additive: a new error code and three new `error.*` fields. See
  `docs/cli/netlist.md`, "A wire record with missing coordinates is a failure,
  not a netlist".
