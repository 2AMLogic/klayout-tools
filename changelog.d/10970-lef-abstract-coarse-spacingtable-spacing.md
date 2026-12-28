- `klt lef-abstract --obs-mode coarse` now opens pin access on sky130 and
  IHP sg13g2 (additive; `schema_version` unchanged). Their routing layers
  state no plain `SPACING <v> ;`, so every layer over a pin stayed closed
  with a `coarse obs: layer '<L>' has no usable WIDTH + SPACING` warning.
  `klayout_tools.lef_header` layers now take `spacing_um`, where the plain
  statement is absent, from the first spacing of the zero-width row
  (`WIDTH 0 <v>`) of a `SPACINGTABLE PARALLELRUNLENGTH` table -- the rule
  for the narrowest wire at the shortest parallel-run-length column
  (sky130 `met1`: 0.14 um). A plain statement still comes first, and a
  `RANGE`/`ADJACENTCUTS`/`BY` form, an `INFLUENCE` or `TWOWIDTHS` table, or
  a table whose first row has a nonzero width still gives `None`, so such
  a layer is still left closed and named. `detailed` mode, `obs_covering_layers`
  and the exit codes are unchanged. A coarse opening on a layer that carries
  a pin of its own is now tested to keep drawn metal in `OBS`.
  [Issue #10970](https://github.com/2AMLogic/klayout-tools/issues/10970).
