- **`klt lvs --engine netgen`: the "did not produce a report file" error
  shows both of netgen's output streams** (#8717): `netgen -batch` always
  prints its version banner to stdout, so the old `stdout or stderr` chain
  never reached stderr -- the stream a diagnostic such as `Cannot find cell
  <name> in layout netlist` lands on. The error now joins the non-empty
  stdout and stderr text (in that order, one per line, ANSI escapes
  stripped) and no longer guesses that a netlist failed to read. The
  `did not produce a report file` prefix, the exit code, and the JSON error
  schema are unchanged; no verdict is affected.
