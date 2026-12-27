- **`klt lvs` `power_connectivity` no longer matches a fragmented supply whose
  pieces share one net name** (#11196). Disjoint nets of one circuit with the
  same name (compared ignoring case) are now told apart and spelled `VDD`,
  `VDD$1`, ... in `findings[].nets[].net`. A report that read `match` for such
  a layout under inline extraction now reads `mismatch`
  (`power.inconsistent_pin_net`, or `power.unexpected_pin_net` when
  `expected_nets` names the pin), as the `layout.netlist` form already did.
