- **`klt lvs` `power_connectivity` no longer matches a substrate tap network
  fragmented into islands that share one net name** (#11233). The flat NMOS
  bulk-net check behind a substrate-layer LEF pin (sky130 `VNB`, gf180mcu
  `VPW`) spelled every body's net by label text, so two DNWELL islands whose
  taps each read `VSS` both satisfied an expectation of `VSS` and the pin
  matched. Bulk nets are now told apart by net with the rule #11196 gave the
  power rows: the later net is spelled `VSS$1` in `findings[].nets[].net` and
  does not reach `VSS`. A report that read `match` for such a layout under
  inline extraction now reads `mismatch` with `power.unexpected_pin_net`;
  `vss` beside `VSS` is the same collision. A tap network drawn as one net,
  or joined by `layout.join_same_named_nets: true`, still matches, and a body
  on the deck's synthesized substrate identity (`vsubs`, `vsubs_iso<n>`) is
  still read as one when a drawn net of that name makes it `vsubs$1`. Only the
  unsuffixed net satisfies the expectation, and which net keeps the bare name
  follows net order: a tied island beside a separate `VSS`-labelled conductor
  no body reaches matched in the layouts measured, and a finding naming
  `VSS$1` on such a layout means the body-less net came first.
