- **sg13g2 `inductor2` on TopMetal1 leads extracts connected, and the merged
  `klt pex` route carries their parasitics** (#12242). The curated deck joined
  inductor pins to one top metal only, so the PyCell's TopMetal1 leads were
  cut off from the device; pins now join both, as the PDK runset's global
  `connect` does. On `--engine klayout-runset --deck sg13g2`, a routed
  inductor's runset conductors are now identified (the runset cuts the `IND`
  marker out of them), where its nets were previously left without R/C and
  `--pins` was refused with `merged_pin_unresolved`.
