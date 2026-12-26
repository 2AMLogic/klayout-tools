- **`klt netlist --check --subckt NAME` checks one cell of a committed
  multi-cell deck** (#10851). `--check` compared a committed netlist whole, so
  a deck concatenating several independently exported `--block` cells always
  reported `drifted` against any one of its schematics, and a project had to
  write its own splitter. With `--block --check`, `--subckt NAME` now compares
  only the top-level `.subckt NAME` definition of the `--output` deck against
  the regenerated block (whole tokens, case-insensitive; comments, continuation
  lines, `.macro` … `.eom` and nesting read as ngspice reads them, so a second
  definition is counted), through the same path, layout, comment and port-order
  normalization as the whole-file check. The verdict keeps `match` (exit `0`) /
  `drifted` (exit `3`); a missing, duplicate, unterminated or `.control`-hidden
  definition on either side cannot match and is reported as `drifted` naming the
  side. The additive `drift.selection` object (`subckt`, `scope`, and per side
  the compared line span or the `problem`) and a text `selection:` line state the
  scope: other blocks, deck-level cards and comments are not compared, so the
  caller checks each cell with its own invocation. `drift.committed_*` keep
  describing the whole `-o` file; `drift.compared_content_hash` is the
  normalized definition. `--subckt` without `--block --check` is a usage error
  (exit `2`) and is refused under `--backend batch` (exit `1`). Local backend
  only. The whole-file check and generation are unchanged; no
  `schema_version` bump.
