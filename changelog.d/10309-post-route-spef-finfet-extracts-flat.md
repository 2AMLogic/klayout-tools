- **`klt place-and-route` with `post_route_spef: true` completes on the ASAP7 FinFET deck again** (#10309).
  Since #9324 the pass behind `spef_sta` handed `klt extract --parasitics` every `MACRO`
  of the resolved cell LEF as an `--abstract-cells` pattern on every deck, after the
  `request.macros` entries it already abstracted (#9312). `klt extract --deck asap7`
  refuses `--abstract-cells`, `--abstract-cell-lef` and `--pdk` before it reads a
  device, so an ASAP7 route that reached the pass exited 1 with that refusal after the
  route and the DEF→GDS merge had completed, and wrote no SPEF and no SDF — the same
  request completed at `klayout-tools` 0.10.0. The pass now withholds the abstraction
  on a FinFET deck and extracts flat, as it did then: no pattern, no LEF, no PDK.
  `docs/cli/place-and-route.md` states the exception under "Hard macros are abstracted".
  Nothing changes on a planar deck.
