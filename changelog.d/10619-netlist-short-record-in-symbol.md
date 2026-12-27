- **`klt netlist` fails on a drawing or text record that is short of its
  numbers inside a symbol file** (#10619). xschem reads a `.sym` with the
  loader it uses for an embedded definition, so a record such as
  `L 4 0 0 10` on the line before a pin discards the pin with it. The port
  then disappeared from the `.subckt` line and from every instance of the
  symbol together, the deck simulated with one connection missing, and the
  run reported `generated` with `--check` reporting `match` (#10586 in a
  `.sym`). The run now exits `1` with `error.code: "short_drawing_record"`
  and writes nothing, and `error.short_drawing_records` names the file, the
  record and the pin. A finding in a symbol file carries `symbol` in place of
  `schematic`. The symbol files are found from the instances' references on
  xschem's symbol search path, so a primitive's symbol is covered although
  the deck never names it; a symbol no instance names, one a sheet embeds,
  and a generator program are not read. `L 4 0 0 10 {}` and
  `T {note} 0 0 0 0 0.4 {}` before the pin still generate both. The `symbol`
  field is additive. See `docs/cli/netlist.md`, "A drawing or text record
  short of its numbers takes the next line with it".
