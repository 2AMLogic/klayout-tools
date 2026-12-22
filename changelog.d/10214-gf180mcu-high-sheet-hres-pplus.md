- **`klt gen res_array` on gf180mcu draws the high-sheet flavours (`1k`/`2k`/`3k`) the way the PDK's own `HRES` deck measures them** (#10214, 2026-12-21).
  The body carried no `Pplus`, and `rule_decks/hres.rb` selects a high-sheet
  resistor with `poly2_drawn.interacting(pplus).interacting(sab).interacting(res_mk)`
  then `.interacting(resistor)`, so the selector was empty, no `HRES.*` rule
  evaluated the block and `klt drc --engine klayout` reported it clean while
  the foundry's own `draw_ppolyf_u_high_Rs_res` geometry would have drawn it
  with Pplus over both contacted heads. A unit now carries that cell's four
  enclosures, turned to the generator's end-contacted unit: `Pplus` over each
  contacted head, at least 0.18 µm past its poly and ending at the `RES_MK` edge
  (`HRES.7`/`HRES.10`/`HRES.12a`); `Resistor` around the whole poly bar by
  0.4 µm (`HRES.4`); `SAB` 0.28 µm past the body's long edges (`HRES.9`), 0.1 µm
  into each head (`HRES.10`) and 0.22 µm from every contact (`HRES.8`); and
  `RES_MK` equal to the Pplus-defined body. Against the real deck (open_pdks
  `f6eeac7d`, KLayout 0.30.12) the issue's 16-unit fold at `width_um: 1` reports
  no `HRES.*` marker and nothing but the die-level density rules, with all 16
  bodies selected. Who is affected: a high-sheet unit is 0.68 µm longer (the
  head grows from 0.52 µm to 0.86 µm for `HRES.8`), so ports and pitch move;
  the body, the extracted `L` and the `poly_res` device class are unchanged,
  and `klt drc --deck gf180mcu` stays `clean`. `bbox_um` now includes the
  `Resistor` halo, 0.4 µm past the poly on every side, as sky130's and
  sg13g2's precision flavours already do. `HRES.2` wants a
  1 µm Poly2 resistor width: `width_um` is never widened, and a narrower
  high-sheet array now carries a `warnings[]` entry saying the native deck
  will report `HRES.2`. `generic` and every other family are unchanged.
  `klt gen` gained no parameter and no JSON field changes.
