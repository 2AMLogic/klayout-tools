- **`klt lvs` no longer leaves fillers and endcaps in a gate-level Verilog
  reference that also instantiates a tap cell with fewer supply pins**
  (#10160). gf180mcu's `filltie` declares `VDD VSS` while `fill_*`, `endcap`
  and the logic cells declare `VDD VNW VPW VSS`; sky130's `tapvpwrvgnd_1`
  and `fill_*`/`decap_*` differ the same way. A DEF-derived `write_verilog`
  reference instantiates both, and the tap cell used to narrow the derived
  power-pin universe to its own two pins. The four-pin masters were then
  pruned from the layout but not from the reference, and a clean layout
  reported `mismatch` with one `topology` error per filler and endcap master
  plus one per instance. The fillers and tap cells a reference instantiates
  now count as one cell in the derivation, so all of them are pruned from
  both sides. For such a reference the derived universe is the full supply
  set again, so `power_connectivity.power_pins` lists the well ties when the
  layout's abstract cells carry them. `power_pins_derivation.rule`,
  `masters`, `master_count` and `corroborated` are unchanged. A reference
  whose only power-only master is the tap cell derives what it did before.
  See `docs/cli/lvs.md`, "How the power-pin universe is derived".
