- **`klt netlist` fails on an instance with an empty symbol reference** (#10545).
  xschem drops a record such as `C {} 0 0 0 0 {name=M1 ...}` without
  reporting it, so the netlist came out without the device and the run said
  `status: generated`; `--check` then reported `match` against that netlist.
  The run now exits 1 with `error.code: "empty_symbol_reference"` and names
  each record's schematic and line in `error.empty_symbol_references`, before
  anything is written or compared. Subcircuit schematics are read too. Give
  the instance a symbol, or remove the record.
