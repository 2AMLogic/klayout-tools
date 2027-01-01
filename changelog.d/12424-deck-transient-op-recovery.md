- **A `klt sim` deck-list unit whose ngspice streams report a successful
  transient operating-point fallback says so on its own row** (#12424,
  additive; no `schema_version` bump). ngspice exits 0 after replacing a DC
  operating point it could not solve with a transient one, so the unit passed
  with `diagnostics: []` and a caller had to scan each unit's raw streams to
  learn that its sweep may not start from a DC equilibrium. The deck runner
  now appends one `transient_op_recovery` diagnostic (`severity: "info"`,
  `recovered_via: "transient_op"`) to the affected unit, with `occurrences`
  counting the engine's success lines in `stdout.bin` and `stderr.bin`
  together: one for a `dc` sweep that fell back, two when a deck runs that
  sweep twice. The line is the one a corner report's diagnostic is matched on;
  gmin or source stepping alone, a transient op that only started or failed,
  and the deck's own title as ngspice echoes it are not counted. It is
  evidence only: the unit and report `status`, the exit codes, the unit's
  failure and timeout diagnostics, the raw streams, the outputs and their
  hashes are unchanged, and klt grades nothing on it for a deck list. The
  entry is written into `unit.json` with the row, so `--resume` and a `batch`
  or `remote` collection report it once; a runner released at `0.10.18` or
  earlier does not emit it. See `docs/cli/sim.md` "A transient
  operating-point fallback in a unit's streams".
