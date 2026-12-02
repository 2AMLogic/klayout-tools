- **`klt pex` no longer reports a false `model_mismatch` when the schematic
  netlist writes the optional `PARAMS:` separator before a device's parameter
  tail** (#8205): the device-model tally, the instantiated-device count and
  the "is the reference hierarchical?" check each took a card's model to be
  its last token without `=`, so a positional `PARAMS:` displaced the real
  model -- `XM1 d g s b sky130_fd_pr__nfet_01v8 PARAMS: NRD=... NRS=...` was
  tallied as a `PARAMS:` device family, the NFET showed up in
  `extracted_only`, and a marked call into a locally defined `.subckt` was
  counted as a device instead of a hierarchy edge. All three now resolve the
  model as the token before the parameter tail, through the same
  `split_card_assignments` reader the instance and multiplier lints use; a
  genuinely different model still reports `model_mismatch`.
