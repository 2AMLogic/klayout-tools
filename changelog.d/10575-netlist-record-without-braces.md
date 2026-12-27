- **`klt netlist` fails on a record that has no `{...}`** (#10575). xschem
  takes the next `{...}` in the file for such a record, so a wire written as
  `N 0 30 100 30` consumed the instance on the line after it. The netlist came
  out without that instance, the run reported `generated`, and `--check`
  reported `match` against that netlist. The run now exits `1` with
  `error.code: "record_without_braces"` and writes nothing.
  `error.records_without_braces` names each record and the text it consumed
  (`schematic`, `line`, `record`, `consumed_line`, `consumed`), in the top
  sheet or in a subcircuit's schematic. Additive: a new error code and two new
  `error.*` fields. See `docs/cli/netlist.md`, "A record without `{...}` is a
  failure, not a netlist".
