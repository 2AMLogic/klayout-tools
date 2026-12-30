- **SG13CMOS5L PFET arrays now draw the pSD implant** (#12103).
  `klt gen mos_array` with `flavor: "pfet"` on `ihp-sg13cmos5l` draws pSD
  (14/0) over every unit and dummy device (0.30 µm enclosure, 0.40 µm with
  `voltage_flavor: "hv"`). Without it the device was not a PMOS in silicon.
  The NWell enclosure grows to 0.31 µm / 0.62 µm, and the `WELL_TAP` pad moves
  0.03 µm further out for `hv`, so PFET array geometry and port coordinates on
  that family change.
- **`klt drc --deck sg13cmos5l` reports unimplanted PMOS active** (#12103):
  `coverage.implant_warnings` names cells with gate-crossed Activ inside NWell
  that has neither pSD nor nSD.
