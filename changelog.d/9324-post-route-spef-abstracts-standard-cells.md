- **`klt place-and-route` with `post_route_spef: true` abstracts the platform's standard cells in its own extraction** (#9324, 2026-12-07).
  The `klt extract --parasitics` pass behind `spef_sta` now hands every `MACRO` of the
  resolved cell LEF to `--abstract-cells`, with that LEF as a further `--abstract-cell-lef`
  pin source, alongside the `request.macros` entries it already abstracted (#9312). Always
  on, no request knob: the pass times the top-level routing and never wants a standard
  cell's internal parasitics. The top-level nets' `*D_NET` names and `*CONN` entries, the
  SDF and the design-side annotation counts are unchanged, and a standard cell with no
  resolvable pin now fails the pass by name instead of being left flat. It is not the
  speed-up it was filed as: on a 120-cell top with one 1 kB sky130 SRAM the extraction took
  1782.8 s with the macro alone abstracted and 1800.4 s with every standard cell abstracted
  too, on the same host and design, because the time is in `parasitics_compute` over the
  kept routing metal, not in device recognition (#9372).
