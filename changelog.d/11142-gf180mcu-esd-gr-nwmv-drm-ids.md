- **gf180mcu DRC checks `ESD.3a`, `GR.4`, `GR.6`, `GR.11` and `NW.1a_MV`, and
  curated reports name each rule's official id** (#11142). A layout with a
  `GUARD_RING_MK` (167/5) marker can now report violations it did not before:
  metal or COMP on the marker below 12 um / 16 um, or a marker with no Pad
  opening (`GR.11`, which the foundry runset runs by default). `klt drc` adds
  `coverage.drm_rule_ids`, mapping deck rule ids to official ids.
