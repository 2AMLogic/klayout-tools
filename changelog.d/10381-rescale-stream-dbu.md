- **`klt rescale` refuses a `--dbu` the output format cannot carry, before reading the input** (#10381).
  A target above one metre written to `.oas` or `.oas.gz` used to exit 0 and
  replace the output with a stream KLayout cannot read back (`Invalid
  resolution of 1e-07`). A GDS2 target below the `UNITS` record's range, or
  on a mantissa boundary inside it, exited 0 and read back with a database
  unit of zero. One above the range surfaced KLayout's internal assertion
  text, and a far larger one a traceback from the grid check. Each now exits
  1 with one error envelope naming the target unit on stderr, empty stdout
  and the output path untouched. The limits are the ones `klt draw` applies
  to `params.dbu_um` (#10312, #10325), now stated once in a shared module.
  The shared stream writer applies them too, to the unit of the layout it is
  about to write. `klt clip`, `klt cut` and `klt draw` on a base layout, and
  every other verb that writes a stream through it, now refuse such a unit
  with `could not write output '<path>': the database unit (<unit> um)
  cannot be ...` instead of writing the stream. Units that round-trip are
  written as before, and no JSON field changed.
