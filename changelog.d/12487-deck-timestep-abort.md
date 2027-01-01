- **A `klt sim` deck-list unit whose ngspice streams report a timestep abort
  says so on its own row, whatever its exit code** (#12487, additive; no
  `schema_version` bump). In `-b` mode ngspice carries on to the next command
  of a `.control` block after an analysis aborts, so a unit whose transient
  gave up with `doAnalyses: TRAN:  Timestep too small` exited 0 once a later
  analysis completed, and it was reported `pass` with `diagnostics: []`. The
  deck runner now appends one `timestep_too_small` diagnostic
  (`severity: "error"`) to the affected unit: `time_s`, `timestep_s` and
  `node` of the first abort line, read by the pattern a corner report uses
  and `null` where the line does not state them as a finite number, and
  `occurrences` counting the abort lines in `stderr.bin` and `stdout.bin`
  together. Stepping narration without that report, the phrase inside a
  longer line or in another letter case and the deck's own title as ngspice
  echoes it on the same stream are not counted, and other ways an analysis
  can end are not classified. It is evidence only: the unit and report `status`, the counts, the exit codes,
  the unit's failure, timeout and `transient_op_recovery` diagnostics, the
  raw streams, the outputs and their hashes are unchanged, and klt grades
  nothing on it for a deck list, so a passing unit can carry it. The entry is
  written into `unit.json` with the row, so `--resume` and a `batch` or
  `remote` collection report it once; a runner released at `0.10.18` or
  earlier does not emit it. See `docs/cli/sim.md` "An aborted analysis in a
  unit that passed".
