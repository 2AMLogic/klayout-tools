- **gf180mcu extraction declares the `npolyf_u`, `nplus_u` and `pplus_u`
  unsalicided resistors** (#9403, 2026-12-08). A `RES_MK` (110/5) body of
  one of these three classes used to extract as no device: `klt extract`
  reported a short between the two heads, a deck-coverage-gap warning and the
  "claimed by no declared resistor class" warning, and `klt lvs` refused a
  reference naming the class. Each now extracts as one device at the foundry
  runset's sheet resistance — `npolyf_u` (Poly2 + `Nplus` + `SAB`) 310 Ω/□,
  `nplus_u` (`Comp` + `Nplus` + `SAB`, outside `Nwell`) 60 Ω/□, `pplus_u`
  (`Comp` + `Pplus` + `SAB`, wholly inside `Nwell`) 185 Ω/□ — with `l_um`,
  `w_um` and `r_ohm`, and appears in `device_classes` and `klt deck devices`
  with its `res_extraction.lvs` provenance. `npolyf_u` and `nplus_u` tie `w`
  to the substrate; `pplus_u`'s `w` is the Nwell's contacted net, as the
  runset's `nwell_con` has it (a body crossing the well edge extracts
  nothing). The upstream `*_exclude` members this deck carries layers for are
  subtracted; `res_exclude` stays unmodelled, as for `ppolyf_u`. All three
  declare the 220 nm SAB enclosure band (#5889), so SB.10- and SB.7-compliant
  drawings extract. A `subckt-call` reference using any of the three names
  converts and matches without a `device_map`, and `--pdk` binds each to its
  real three-pin `.subckt` (`X … pplus_u r_length=… r_width=…`, the third pin
  the Nwell net). JSON-visible change to `klt extract` `devices[]`/
  `device_counts` and to `klt lvs` for layouts drawing these bodies: they
  gain one device and one extra net per marked body. The `res_exclude` set,
  the `_dw` and salicided `_s` variants and `klt gen` support are unchanged.
  Measured against the native `gf180mcu.lvs` on the same fixtures: same class,
  R, L, W and `W` net. Who is affected: gf180mcu layouts that draw these
  resistors. The deck content hash changes. Also in this change: a drawn
  resistor whose body is `Comp` now registers its head layer with the
  netlist and joins it to `contact` and the MOS source/drain layers, which
  the poly- and metal-body classes never needed (their terminal is the
  registered conductor itself), and the `--pdk` writer gives a well-bulk
  resistor its third pin (`ResistorWell(inside=True)`, the #8355 idiom) as it
  always did a `bulk_to_substrate` one.
