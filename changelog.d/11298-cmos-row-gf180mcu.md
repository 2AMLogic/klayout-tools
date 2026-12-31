- **`complete_row_geometry` now completes gf180mcu 3.3 V CMOS rows** (#11298):
  `nfet_03v3` / `pfet_03v3` and the generic MOS names, with `Comp` taps under
  `Nplus` / `Pplus`, contacts directly on Metal1, an n-well, rails and access
  points labelled on `Metal1_Label`. It applies the foundry rules the curated
  deck does not enforce (`PL.5a` / `PL.5b`, `DF.4c`, `DF.16`, `NP.12` /
  `PP.12`, `CO.6a` / `CO.6b`, `M1.3`), refuses a gate shorter than `PL.2`'s
  0.28 µm and tap distances beyond 20 µm, and still refuses 5 V / 6 V models as
  `unsupported_model`. The scheduler now keeps a gf180mcu gate's field poly
  0.10 µm (0.30 µm under Dualgate) from a taller neighbouring S/D region, so
  some gf180mcu schedules are wider than before and a saved one has to be
  regenerated. sky130 geometry is unchanged.
