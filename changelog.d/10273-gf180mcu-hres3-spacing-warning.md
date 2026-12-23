- **`klt gen res_array` warns when gf180mcu high-sheet bars (`1k`/`2k`/`3k`) are drawn closer than the native `HRES.3` space** (#10273, 2026-12-22).
  With the head `Pplus` of #10214 the PDK's own deck selects every high-sheet
  body and checks the space between neighbouring Poly2 bars against 0.4 µm,
  but a request below it returned `warnings: []`: the 16-unit fold of #10214
  at `spacing_um: 0.395` was reported clean by the generator and fourteen
  times by `klt drc --engine klayout` (open_pdks `f6eeac7d`, KLayout 0.30.12).
  The warning names the smallest drawn gap and the number of `HRES.3`
  markers. It measures the rounded Poly2 edges within and between rows,
  including dummies. A nominal 0.4 µm row clearance can draw at 0.399 µm.
  Who is affected: nobody's geometry — `spacing_um` is still drawn as
  requested and no JSON field changed. `generic`, other families and
  `drc_hints.notes` are unchanged.
