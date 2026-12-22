- **`klt gen res_array` warns when gf180mcu high-sheet bars (`1k`/`2k`/`3k`) are drawn closer than the native `HRES.3` space** (#10273, 2026-12-22).
  With the head `Pplus` of #10214 the PDK's own deck selects every high-sheet
  body and checks the space between neighbouring Poly2 bars against 0.4 µm,
  but a request below it returned `warnings: []`: the 16-unit fold of #10214
  at `spacing_um: 0.395` was reported clean by the generator and fourteen
  times by `klt drc --engine klayout` (open_pdks `f6eeac7d`, KLayout 0.30.12).
  The request now carries a `warnings[]` entry naming `HRES.3`, the drawn gap
  and how many such gaps there are, matching the deck's marker count. The
  check reads the gaps as drawn, per row and with dummies counted as
  neighbours, so a `spacing_um` the grid widened to 0.4 µm, a lone unit and a
  one-column fold without dummies are not warned; nor are bars that abut at
  `spacing_um: 0`, which are one polygon the deck has no space to check.
  Who is affected: nobody's geometry — `spacing_um` is still drawn as
  requested and no JSON field changed. `generic`, other families and
  `drc_hints.notes` are unchanged.
