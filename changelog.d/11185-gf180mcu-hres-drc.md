- **gf180mcu curated DRC checks the high-sheet poly-resistor rules** (#11185):
  `HRES.1`-`HRES.10`, `HRES.12a` and `HRES.12b` leave
  `coverage.unmodeled_rules`. A body is selected by `Poly2`, `SAB`, `RES_MK` and
  `Resistor`, not by `Pplus`, so one with no `Pplus` on its contact heads now
  reports `HRES.7` and `HRES.10` instead of reading `clean`. High-sheet
  `klt gen res_array` output narrower than 1 um now reports `HRES.2`.
