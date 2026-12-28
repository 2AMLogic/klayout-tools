- **`klt lvs` writes an IHP `npn13G2*` call as `nx=<Nx> m=<m>`, so a multi-emitter HBT pairs under `sg13g2.lvs`** (#11558, 2026-12-27).
  `engine: "klayout-runset"` with `reference.form: "subckt-call"` wrote an
  `X.. C B E S npn13G2{,l,v}` call the way the pinned xschem symbols'
  `lvs_format` does: `le= we= m=<Nx>`, with no `nx` and the call's own `m`
  dropped. The runset that reads that card disagrees with its symbols:
  `custom_bjt_extractor.lvs` sets `Nx` to the emitter count of the device it
  extracted and `m` to `1`, and `CustomBJT4` compares `we`, `le`, `Nx` and
  `m`. A device with more than one emitter therefore never paired (the card
  read `Nx=1, m=8` against the layout's `Nx=8, m=1`), and a call with
  `Nx=1 m=4` read `m=1`. The card is now written `le= we= nx=<Nx> m=<m>`,
  the form `map_bjt_params` reads as two independent parameters, each
  defaulting to `1`; `npn13G2`, `npn13G2l` and `npn13G2v` alike, under
  either IHP runset. Behaviour change: a schematic that used `Nx=4` to stand
  for four separate parallel single-emitter devices used to pair with the
  layout's combined `Nx=1, m=4` and now mismatches -- under the deck's
  definition of `Nx` that mismatch is correct. `Q` cards already native in
  the source (xschem's own LVS export included) are kept as written, and
  `pnpMPA` is unchanged. Verified on the PDK's `bjt_devices/npn_adv`
  testcase, which carries `Nx` 2 to 10 over all three models: all ten cards
  as calls compare with the same tallies and findings as the native netlist
  (none paired before), and a wrong `Nx` or a dropped `m` still leaves
  exactly that device unpaired. The `npn13G2v` 67-device comparison is
  unchanged.
