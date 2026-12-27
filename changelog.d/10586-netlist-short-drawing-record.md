- **`klt netlist` fails on a drawing or text record that is short of its
  numbers and takes the next line with it** (#10586). xschem skips the line
  break to look for a missing number, and when it does not find one it
  discards the rest of the line it stopped on. A record such as
  `L 4 0 0 10` before an instance therefore lost that instance, the run
  reported `generated`, and `--check` reported `match` against that netlist.
  The run now exits `1` with `error.code: "short_drawing_record"` and writes
  nothing. `error.short_drawing_records` names each record and the line
  xschem discarded with it (`schematic`, `line`, `record`, `discarded_line`,
  `discarded`), in the top sheet or in a subcircuit's schematic, including a
  short record inside an embedded symbol's definition. A short
  record that stops on its own line, such as `T {note} 0 0 0 0 0.4 {}`, still
  generates. If the exporter omits its configured layer count and its warnings
  leave the boundary ambiguous, the error is `xschem_layer_count_unavailable`.
  Both error codes and the three new `error.*` fields are additive. See
  `docs/cli/netlist.md`, "A drawing or text record short of its numbers takes
  the next line with it".
