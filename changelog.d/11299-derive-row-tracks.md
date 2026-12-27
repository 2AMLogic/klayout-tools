- **`klayout_tools.cmos_row_grid.build_row_grid` derives the legal M1/M2
  tracks and obstacle clearances for one complementary CMOS row from the
  PDK rules** (#11299, new library call returning `klt.cmos_row.grid/1`, with
  the cited rule table in `klayout_tools.cmos_row_rules`; no CLI or JSON
  field changes): it takes the row DBU scale, the PDK variant, the
  cell box, the terminal access boxes and the static conductors, and returns
  the wire-legal nodes, wire edges and via edges a row router may use, with
  every modelled rule cited by id, source and variant. The pitch is the
  largest landing pad plus space over the two metals (sky130 460 DBU, gf180mcu
  660 DBU at 1 nm), so adjacent tracks clear each other with wires or pads.
  Clearance follows width: sky130 `m1.3ab` / `m2.3ab` (0.28 um over 3 um) and
  gf180mcu `M1.2b` / `M2.2b` (0.30 um over 10 um in length and width) replace
  the plain space, which the curated decks list as unmodelled. Distances round
  up to whole DBU, a scale that cannot express the fixed via is
  `unsupported_scale`, and obstacles owned by another net or null, and other
  nets' terminal access boxes, block on their own layer while same-net
  geometry passes. See
  `docs/design/cmos-row-contract.md`.
