- **`cmos_row_router.route_row` routes a completed CMOS row** (#11300). It
  takes the `klt.cmos_row.geometry/1` document and returns
  `klt.cmos_row.routing/1`: merged wires and vias that join every net's
  terminals on the M1/M2 grid, on sky130 and gf180mcu. Pads between tracks
  are reached by straight or bent stubs and by vias under the pad centre; a
  path that would notch its own net is searched again; a net the lexical
  order cannot route goes first with the earlier nets' edges priced up. An
  unroutable net raises `unroutable` naming the net and terminal, with no
  partial route. The rule table now resolves the minimum metal area per
  family (`m1.6` / `m2.6`, `M1.3` / `M2.3`), so `klt.cmos_row.grid/1` cites
  `M1.3` and `M2.3` for gf180mcu as literals. The six in-tree rows and the
  sky130 TG mux route; the gf180mcu TG mux is reported `unroutable` (see the
  contract's Routing section; tracked in #11933).
