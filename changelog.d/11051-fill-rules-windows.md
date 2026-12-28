- **`klt fill --rules` takes a window and a step per density limit, exempt
  regions and a minimum over a sum of layers** (#11051). `--window` was one
  value for every layer and every limit, the windows did not move, no region
  was exempt from them, and no minimum could cover several layers. An entry
  now takes four additive keys. `min_window_um` / `min_step_um` and
  `max_window_um` / `max_step_um` give each limit its own window and how far
  it moves between checks: squares that start at the boundary's lower-left
  corner, clipped where they overhang it, so a rule such as 20 % in any
  50 um window stepped by 10 um can be stated. The cap is checked on the merged
  drawing and fill in each held window, including at sloped edges, and a
  minimum still short there takes further eligible sites. Areas are exact to
  half a square database unit.
  `exempt_layers` names marker layers whose shapes excuse every window that
  touches them at an area, edge or corner. An exempt window has no miss, and
  fill may still go there. `sum_min_density` is
  `{"layers": [[l, d], ...], "min": f}`: a minimum on the summed density of
  those layers and the entry's own, each layer counting its drawing and the
  fill the file maps it to, with per-layer areas added rather than their
  union. The extra fill goes to the stating entry's own fill destinations.
  Entries with a sum run after the others, in file order, and patterns ahead
  of the first of them, so a sum counts pattern fill too. Reported misses
  account for fill placed by every entry and pattern and are measured on the
  written geometry. A named layer left out by `--layers` counts its drawing
  and the fill already in the input. The new keys are for `layers` entries;
  pattern levels take `min_density` / `max_density` only. Each layer's report
  adds
  `min_window_um`, `min_step_um`, `max_window_um`, `max_step_um` (the entry's
  own, else `--window` stepping by its own size), `exempt_layers` and
  `sum_min_density`, and a miss may read `"missed": "sum_min"`. Each such miss
  carries `applied_window_um` / `applied_step_um`, the window and step checked
  after rounding to the database unit. A window key
  without its limit, a step above its window, `exempt_layers` without a
  density limit, and a sum that names the entry's own layer or another
  entry's fill layer exit `1`. `density_before` / `density_after` stay over
  `--window`. A file without the new keys behaves as before, and the
  built-in `sky130` / `gf180mcu` path is untouched. The window arithmetic
  moved to the new `fill_windows.py` to keep `fill_rules.py` under the
  file-size limit. No process data was added.
