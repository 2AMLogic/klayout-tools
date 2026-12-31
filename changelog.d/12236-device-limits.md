- **`klt device-limits` reports devices outside the PDK's per-device size
  limits before layout** (#12236). It reads a SPICE netlist and its
  `.include` closure and checks SG13G2 `cap_cmim` / `cap_rfcmim` area against
  `MIM.f` (min 1.30 um^2) and `MIM.g` (max 5625 um^2), which the models do not
  bound and the curated `sg13g2` DRC deck does not transcribe. Sizes it cannot
  read are listed as not evaluated, and a PDK with no limit data is
  `not_checked`. Opt-in: `klt netlist` and `klt sim` are unchanged.
