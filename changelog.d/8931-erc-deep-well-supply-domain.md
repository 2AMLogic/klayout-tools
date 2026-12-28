- **`klt erc` checks gf180mcu's DF.15a/DF.15b deep-well supply assignments**
  (#8931). A spec that declares the optional `rail_bindings` fragment
  (`{"vdd_3v3": "<net>", "vdd_5v6v": "<net>"}`) and selects `--deck gf180mcu`
  now grades every NCOMP in DNWELL outside LVPWELL against the rail its
  foundry row assigns: the confirmed rail is coverage `checked`, a switched
  or pumped net is an `erc.supply_domain` finding, an unnamed or
  unresolvable net is a finding in one of the two *unknown* states, and an
  NCOMP under a marked 10 V device is skipped — never passed or failed —
  because the public rule states no supply for it. Without the fragment the
  report is byte-identical.
