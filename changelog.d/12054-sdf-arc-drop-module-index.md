- **`klt functional-verification` no longer rescans the Verilog sources once per
  SDF cell type when dropping unmatched `IOPATH` arcs** (#12054). The
  `ifnone` edge-sensitive drop and the bus-output bit-select drop now read each
  source once, however many `CELLTYPE` names the SDF has. The arcs dropped,
  their counts and the rewritten SDF are unchanged.
