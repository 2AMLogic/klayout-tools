- **`klt extract` no longer extracts a gf180mcu N-LDMOS inside `DNWELL`**
  (#8438, `klt extract` `schema_version` unchanged): `nfet_10v0_asym` is now
  derived minus `DNWELL` (12/0), as the foundry `gf180mcu.lvs` does
  (`mos_derivations.lvs`; MDN.14 forbids `MVSD` on `DNWELL`). A finger that
  `DNWELL` overlaps yields no device and no `nfet_06v0`/`nfet_03v3`
  fall-through. If every device under an `LDMOS_XTOR` shape is removed, the
  shape is reported in `unsupported_devices[]` (`kind: "ldmos"`). `DNWELL`
  closer than 6 um without overlapping remains a DRC finding only, and the
  device is still extracted. `pfet_10v0_asym` is unchanged.
