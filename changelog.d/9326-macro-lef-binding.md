- `klt place-and-route` and `klt sta` accept a netlist module name in
  `macros[].cell` when the vendor LEF declares a different master.
  `provenance.derived_macro_lefs` records the bindings, artifact paths,
  and content hashes of the generated abstracts (#9326).
