- **`klt lvs` resolves the sky130 standard-cell library's own device wrappers without a `reference.device_map`** (#9070, 2026-12-05).
  `sky130_fd_pr__special_nfet_01v8` and `sky130_fd_pr__special_pfet_01v8_hvt` are curated
  sky130 aliases: the PDK defines each as a one-device wrapper around the regular model, and
  `sky130_fd_sc_hd.spice` instantiates both. A `reference.form: "subckt-call"` request with
  `reference.deck: "sky130"` now converts those `X` cards to plain `nfet`/`pfet` instead of
  exiting 1 with "are not known devices for the requested deck"; with
  `options.compare_mos_flavour` the pFET wrapper becomes `pfet__hvt`. An explicit
  `reference.device_map` entry for either name still wins. On `engine: "klayout-runset"` the two
  names now take the curated conversion like every other curated sky130 device, rather than the
  `DEVICE_LIST` pass-through to the runset's own reader.
