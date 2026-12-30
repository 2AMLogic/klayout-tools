- **`klt extract --parasitics` is faster on routed blocks** (#12187): the
  vertical-overlap coupling pass no longer compares every net on a metal level
  with every net on the level above. A box-tree query over per-net polygon
  bounding boxes picks the candidate pairs, so only nets with shapes near each
  other are intersected. Coupled pairs, capacitances, ground deductions, the
  netlist and the SPEF are unchanged.
