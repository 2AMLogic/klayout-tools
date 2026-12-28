- **gf180mcu curated DRC checks the low-sheet poly-resistor rules** (#11191):
  `PRES.1`-`PRES.7`, `PRES.9a`, `PRES.9b` and their `LRES.*` counterparts leave
  `coverage.unmodeled_rules`. A body is picked by `Poly2`, `SAB` and `RES_MK`
  and checked whole once an implant overlaps it, so a resistor whose doping
  leaves its heads bare, or stops at its heads, now reports `PRES.5` or
  `LRES.5` instead of reading `clean`; a marked body no implant covers is
  reported under both.
