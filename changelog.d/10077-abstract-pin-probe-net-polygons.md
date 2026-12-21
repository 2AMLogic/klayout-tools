- **`klt extract --abstract-cells` answers a recurring supply rail from its
  own polygons instead of one `probe_net` per fill and tap placement**
  (#10077). `LayoutToNetlist.probe_net` costs time in proportion to the
  extracted netlist's size, so on a flat block of repeated standard cells the
  pin-wiring pass spent most of its time re-probing the same two rails for
  every power-only placement. A net that has resolved eight times on one
  probe layer is now read back once and answered from its merged polygons;
  the cache bounds containment work per point, including on rails with tap
  stubs. Every point outside the indexed pieces or on their edges is probed
  as before. On the original synthetic 102,400-instance rectangular-rail
  block of `scripts/abstract_cells_bench.py`
  the probe count fell from 307,220 to 102,436 and the wiring phase from
  5.77 s to 4.04 s with an identical netlist. With the bounded cache, a
  25,600-instance block with tap stubs reduces wiring from 2.31 s to 1.74 s
  with an identical netlist. The same benchmark records that
  `Netlist.dup`, not the wiring, dominates that extraction: 79 % of the run at
  102,400 instances and growing faster than the design.
