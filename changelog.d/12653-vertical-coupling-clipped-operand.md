- **`klt extract --parasitics` no longer stalls on a supply net** (#12653): the
  vertical-overlap coupling pass cut an operand with far more polygons than its
  partner's down to the polygons near the partner's before each boolean, so a
  die-wide supply rail is no longer intersected whole with every small net
  above or below it. Coupled pairs, capacitances, ground deductions, the
  netlist and the SPEF are unchanged.
