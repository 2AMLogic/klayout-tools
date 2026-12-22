- **`klt extract --deck sky130 --pdk` writes a metal resistor's `L=`/`W=` in bare micrometres and says its value is corner-fixed** (#10429).
  Since #10380 a marked `res_generic_m1`..`m5` bar is written under the PDK's
  own model, `R$1 RA RB 0.72 sky130_fd_pr__res_generic_m1 L=6U W=1U`. Every
  MOS corner file of `sky130.lib.spice` includes `all.spice`, which sets
  `.option scale=1.0u`, so those unit-suffixed dimensions reached the model as
  6 pm × 1 pm (ngspice 47: `@r[l] = 6e-12`), while the same deck's poly `X`
  call (`l=6 w=1`) reached its resistor as 6 µm × 1 µm. The explicit value hid
  it; with the value removed the model returned a negative resistance. The
  PDK-bound card is now `R$1 RA RB 0.72 sky130_fd_pr__res_generic_m1 L=6 W=1`,
  the bare-micrometre convention of the family's `X` calls. The extracted
  value, the nodes, `devices[]` and the simulated resistance are unchanged,
  and the unbound card (no `--pdk`) keeps `res_generic_m1 L=6U W=1U`.
  `klt lvs` reads a bare `L=`/`W=` under that model name as micrometres (a
  suffixed or exponent literal stays absolute SI, and a netlist that declares
  its own `.option scale` is scaled by it alone), so the new card, an older
  `L=6U W=1U` deck and a hand-written unit-suffixed reference all recover
  0.72 Ω, 6 µm and 1 µm and match under `compare_parameters: ["R", "L",
  "W"]`. The value stays explicit because it is the figure LVS compares, so
  PDK process corners do not move these devices (0.7200 Ω at 30 °C in every
  section, where the model alone gives 0.681/0.780/0.884 Ω at `ll`/`tt`/`hh`)
  while the model's temperature coefficients still do (0.5609 Ω at −40 °C,
  0.9395 Ω at 125 °C). Extraction now reports that in one aggregate
  `warnings[]` entry whenever it writes one or more of these cards; a
  poly-only or `--pdk`-less extraction raises none. `docs/cli/extract.md`'s
  "SPICE model binding" section carries the card example and the figures.
