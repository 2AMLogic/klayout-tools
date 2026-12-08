- **`klt lvs`: `options.compare_mos_flavour` names a `pfet_10v0_asym` reference `pfet__10v0_asym_p`** (#9394, 2026-12-08).
  The curated gf180mcu flavour table listed both drain-extended LDMOS models
  under both the NMOS and the PMOS flavour, so a `pfet_10v0_asym` `X` card
  resolved to the NMOS flavour and a correct `pfet_10v0_asym` layout compared
  as `pfet__10v0_asym_p` against `PFET__10V0_ASYM_N`: a `device.unmatched`
  mismatch on a correct design. `nfet_10v0_asym` still resolves to
  `nfet__10v0_asym_n`, every other curated model resolves as before, and a
  swapped-flavour reference is still a mismatch with the option on.
  `docs/cli/lvs.md` now also states which layout class each `NAT`/`Dualgate`
  combination gives the native-Vt NMOS: a multi-finger `NAT` + `Dualgate`
  device measures `nfet__06v0_nvt` on every finger and matches an
  `nfet_06v0_nvt` reference with the option on, and which marker is missing
  when the layout device reports `nfet__06v0` or plain `nfet` instead.
