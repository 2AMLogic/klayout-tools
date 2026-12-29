- **`klt place-and-route --from-def --gds` no longer depends on where a DEF
  puts `END <section>`** (#12038). With the closing keyword on the same line as
  the last record, `PINS`, `NETS` and `BLOCKAGES` geometry was required of the
  committed GDS as power grid (a false `matches_def: false`), and an inline
  `END SPECIALNETS` skipped the grid comparison, so a GDS missing its straps
  reported `matches_def: true`. Re-run any `--from-def --gds` result whose
  `verified_grid_nets` is empty. The `SPECIALNETS` audit and the DRCFILL scan
  now read every such layout alike.
