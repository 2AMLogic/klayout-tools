- **`klt signoff` item 11 can resolve a gf180mcu route's skipped LEF rules** (#11758).
  Every gf180mcu route is `ok_partial` because OpenROAD skips
  `LEF58_EOLENCLOSURE` on `Via1`-`Via4`, so citing one could never pass. A
  `klt drc --engine klayout` report of the PDK's `gf180mcu.drc` runset on the
  same GDS, cited beside the route, now resolves each skip whose foundry rules
  (`Vn.3c`/`Vn.4b`) ran clean. The met citation lists them under
  `power_delivery.lef_rule_skips`; the route's own status is unchanged. The
  runset must match a pinned PDK revision by the digests of its entry script
  and rule files; a same-named `--deck-file` resolves nothing.
