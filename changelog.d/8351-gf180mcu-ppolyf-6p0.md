- **gf180mcu: 6.0 V-area high-sheet-rho poly resistors extract as `ppolyf_u_<n>k_6p0`** (#8351, 2026-11-30).
  JSON-visible change for layouts that draw a `Resistor`-marked poly resistor
  inside Dualgate (55/0), such as the 5/6 V PCell. `klt extract`/`klt lvs`
  device classes now report `ppolyf_u_1k_6p0`/`_2k_6p0`/`_3k_6p0` (chosen by
  `poly_res`) where they previously reported the base `ppolyf_u_<n>k`, matching
  the foundry runset. Bodies outside Dualgate are unchanged. The
  `subckt-call` reference converter now accepts the three `_6p0` names without
  a `device_map`. A 6 V reference against a 3.3 V layout, or the reverse, is now
  a class mismatch instead of matching through an alias. DNWELL variants are
  tracked in #8355.
