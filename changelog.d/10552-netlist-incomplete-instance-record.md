- **`klt netlist` fails on an instance record that lacks placement fields**
  (#10552). xschem drops a record such as
  `C {devices/code_shown.sym} 0 0 {name=CODE ...}`, which has two of its four
  placement fields, with `WARNING: missing fields for INSTANCE object,
  ignoring.` on stderr. The netlist then came out without the device, the run
  reported `generated`, and `--check` reported `match` against that netlist.
  The run now exits `1` with `error.code: "incomplete_instance_record"` and
  writes nothing. `error.incomplete_instance_records` names each record klt
  located (`schematic`, `line`, `record`), in the top sheet or in a
  subcircuit's schematic. Additive: a new error code and three new `error.*`
  fields. See `docs/cli/netlist.md`, "An instance record with missing
  placement fields is a failure, not a netlist".
