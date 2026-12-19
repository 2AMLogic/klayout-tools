- **`klt lvs` gives `sg13cmos5l.lvs` the IHP native-card conversion `sg13g2.lvs` had, and converts `pnpMPA` calls under both** (#9437, 2026-12-08).
  `engine: "klayout-runset"` with `reference.form: "subckt-call"` selected
  the native-card path (#7836, #7855) by the runset's file name alone
  (`sg13g2.lvs`), although the sibling `sg13cmos5l.lvs` reads through the
  same `custom_reader.lvs`. Under it an xschem export of either PDK compared
  badly three ways: a `sg13_hv_{n,p}mos` call landed under generic
  `nfet`/`pfet` (0 paired against the layout's `sg13_hv_*`), an `rppd` call
  kept the positional `0` its reader misreads as a terminal (0 of 84 paired
  on the PDK's `rppd` testcase), and a `pnpMPA` call was never written at
  all -- the reader dropped it, and the unresolved-call scan exempted it
  because the layout side declares the class, so the device vanished with no
  finding. Both runsets now take the conversion: the MOS, poly-resistor and
  `cap_cmim` cards as before, and `X.. c b e pnpMPA a= p= m=` as the
  three-terminal `Q.. c b e pnpMPA a= p= m=` card the symbol's `lvs_format`
  emits, with the area and perimeter evaluated -- an xschem simulation export
  keeps the symbol's brace expressions (`a={ 1u * 2u } p={ ( 1u + 2u ) * 2 }`)
  -- from `a`/`p` or from `w`/`l`, written as `ev7` writes them
  (`a=2e-12 p=6e-06 m=1`). A `pnpMPA` call that is not three terminals, or
  whose area and perimeter are not both given as suffixed or exponent-form
  numbers (a bare literal is not assumed to be metres), stays a call and is
  reported as `reference.unresolved_subckt_call`, as under `sg13g2.lvs`.
  For `sg13cmos5l.lvs` the scan's declared-class exemption is off too, its
  `device_census.reference_source` folds a CDL `$[model]` wrapper into the
  model as `sg13g2.lvs`'s does, and the `reference_conversion` echo of every
  `subckt-call` runset report gains `native_cards` (`true` for either IHP
  runset, `false` otherwise), so a report says whether the native-card path
  ran. Additive; no `schema_version` bump; a report committed without
  `native_cards` still replays under `--check --rerun`. The
  `sg13g2_passive_pairing` diagnosis is unchanged: it still rides
  `sg13g2.lvs` and `deck: "sg13g2"` only. Measured on the
  pinned `dev@f7bca32` `sg13cmos5l.lvs` (klayout 0.30.12) against the PDK's
  `mos_devices/sg13_hv_{n,p}mos`, `res_devices/rppd` and `bjt_devices/pnpMPA`
  testcases: every card rewritten as a call compares with the same device
  tallies and findings as the native netlist. Who is affected: anyone
  running `klt lvs` against `sg13cmos5l.lvs` with a `subckt-call` reference
  -- a reference that paired only with a hand-written `device_map` now pairs
  without one, and the runset's `subckt-call` report gains `native_cards`.
  Docs: `docs/cli/lvs.md`, "IHP bipolar and MOS calls".
