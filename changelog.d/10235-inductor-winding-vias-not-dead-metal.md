- **`klt extract --deck sg13g2` no longer reports a recognised inductor's own
  winding vias as dead metal** (#10235): the winding cut removed the recognised
  core from TopMetal1/TopMetal2 but left the TopVia2 vias joining it at both
  levels in the generic `vias` graph, where they landed on cut metal only --
  so `dead_metal[]`, `dead_metal_summary` and the aggregate warning carried the
  device's own spiral-to-underpass array (128 clusters per `inductor2` on the
  reporter's layout) as "joins no extracted net". The cut now takes that
  footprint too, for both `inductor` and `inductor3`. Only what lies on
  recognised winding metal at both of its levels goes: a floating via anywhere,
  a via that lands on the winding from one side only, geometry merely sharing
  the `IND` marker, everything under a marker no entry recognised, and the part
  of a via leaving the winding for other routing are untouched and stay
  eligible. Devices, terminal nets and external connectivity are unchanged. See
  [`docs/cli/extract.md`](docs/cli/extract.md) "Dead metal".
