- SG13G2 `mos_array` and `diff_pair` now enclose PFET channel gates with at
  least 0.30 µm of pSD for LV and 0.40 µm for HV, including dummy devices.
  Tight guard rings expand to keep device pSD at least 0.03 µm from the NWell tap
  (#12126). Ring openings are judged as drawn: under-enclosed ring contacts
  are dropped and no tap port is reported over the opening.
