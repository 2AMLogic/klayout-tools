- New `tests/test_librelane_ci_design_layouts.py` runs the layouts
  `librelane-ci-designs` ships (five distinct sky130A GDS files at seven
  paths, three distinct layouts: the `spm` macro, the `user_proj_example`
  design as three byte-distinct files that differ only in header metadata and
  top cell name, and the gzipped `aes_example`) through `klt drc` (the curated `sky130` deck and, where a
  sky130A install and a `klayout` binary exist, the PDK's own pinned
  `sky130A_mr.drc`), `klt extract`, `klt erc` with each layout's own supply
  rails declared, and `klt lvs`. The only completed LVS comparison, `spm`,
  matches its shipped gate-level Verilog on signal and power. The AES comparison
  timed out during extraction. The `spm` tests include rail-bridge (ERC, LVS
  and both DRC decks) and rewired-Verilog negative controls. The native-deck test skips unless the
  `klayout` binary is 0.30.12; 0.30.10 reports 37 findings on the same deck. The `spm` tests are the default tier;
  every check on an 8–16 MB layout carries the existing `slow` marker, and all
  of them skip when the fetched-corpus cache (#8207) is absent.
  `docs/design/librelane-corpora.md` records the inspection, each klt verdict
  with its wall time, the tier of every test and the designs that still need a
  LibreLane run to produce a layout (#8210).
