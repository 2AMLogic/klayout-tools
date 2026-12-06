- **`klt lvs`: `hints.same_nets` can name an unnamed layout net by its `$<cluster id>` expanded name** (#5322, 2026-12-06).
  A GDS-start request compares the netlist its inline extraction produced, where
  a net that no drawn label reached has no stored name. A pair such as
  `["$1409", ...]` used to fail with
  `hints.same_nets: layout net '$1409' not found` before the compare ran, which
  kept a large regular array from reaching a verdict in one request. A stored
  name still wins, a reference name is still looked up by stored name only, and
  an unknown or ambiguous `$<id>` is still an application error (exit 1). With
  connectivity-derived pairs, the GF180 256x32 SRAM compared from GDS to
  `match` (intact) and `mismatch` (cut `CLK` wire) in one request per case in
  the out-of-band measurements linked from `docs/cli/lvs.md`, "Large regular
  arrays".
