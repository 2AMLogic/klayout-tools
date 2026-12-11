- **`klt gen res_array` on sg13g2 draws masks the PDK's maximal DRC deck accepts** (#9799, 2026-12-11).
  A freshly generated `generic`/`rppd`/`rhigh` stripe passed `klt drc --deck sg13g2`
  and the PDK's main deck but failed `sg13g2_maximal.drc`, so a caller wanting a
  DRC-clean stripe had to rewrite the foundry masks afterwards. The generator drew
  `EXTBlock`, `pSD` and `nSD` over the resistor body alone and gave `SalBlock`
  neither a side extension nor a clearance to the end contacts. On a 4.0 × 1.0 µm
  stripe the maximal deck reported `Rsil.e` (×2, `generic`); `Rppd.b`, `pSD.n`,
  `Sal.c`, `Sal.e` (×12, `rppd`); and `Rhi.c`, `Sal.c`, `Sal.e` (×6, `rhigh`). It now
  reports none, on the main deck as well. `EXTBlock`, `pSD` and `nSD` enclose the
  whole unit, end heads included, by at least 0.18 µm; `SalBlock` stays on the body
  and runs 0.20 µm past its long edges; and the `rppd`/`rhigh` end heads grow from
  0.42 µm to 0.56 µm so each end contact sits exactly 0.20 µm from the `SalBlock` end
  (`Sal.e` is the minimum and `Rppd.c`/`Rhi.d` the maximum, and the old masks never
  reached the contacts those two read). The body, the `PolyRes` marker and the
  extracted `L`/`R` are unchanged, and `klt extract` reads the same device class.
  A unit is 0.28 µm longer for `rppd`/`rhigh`, and every sg13g2 poly resistor's
  `bbox_um` now includes the mask halo (from -0.25 µm in x and -0.20 µm in y at the
  default spacing), as sky130's precision flavours already do; port positions move
  with the contacts. `klt gen` gained no parameter, and sky130, gf180mcu and
  sg13cmos5l output is unchanged (sg13cmos5l keeps its body-only masks and is not
  clean on its own maximal deck). The tests in
  `tests/test_gen_res_array_sg13g2_maximal_drc.py` check the geometry and run the
  real deck where it is installed, with a 10 nm `SalBlock` nudge as a negative
  control. New helpers in `gen_res_head.py` and `gen_res_sab.py` (file-size ratchet);
  no JSON field changes.
