- **`klt lvs` with `engine: "klayout-runset"` and `reference.form: "subckt-call"` now matches sky130 two-terminal resistors** (#12562).
  For the sky130 `sky130.lvs` runset a converted resistor call is written
  without the positional `0` value: that runset's reader appends `R=0` to every
  `R` card and read the `0` as a third net, so a correct design with a
  `sky130_fd_pr__res_generic_po` reported `mismatch`. Three-terminal classes
  such as `sky130_fd_pr__res_xhigh_po_1p41` matched before and still do. The
  card is decided where it is written, so a native `R2 c d 0 <class>` card in
  the same reference keeps node `0` as its bulk. Cards for `gf180mcu.lvs`, the
  IHP runsets and any other runset are unchanged.
  For the same runset, the unresolved-call scan and
  `device_census.reference_source` now read the converted reference with a
  reader that supplies the value of a valueless `R`/`C`/`L` card as the runset
  does. Before, one such card made the read fail: `reference_source` was
  `null`, and a reference with a converted MIM capacitor plus a call to an
  undefined subcircuit reported `match`. It now reports
  `reference.unresolved_subckt_call` and `mismatch`.
  `docs/cli/lvs.md` gains a sky130 `subckt-call` recipe covering MOS, resistor
  and MIM devices.
