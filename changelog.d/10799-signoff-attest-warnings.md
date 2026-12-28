- **`klt signoff --attest` reports a warning a passing command printed**
  (#10799). A command check kept a command's output only when the command
  failed, so a `klt netlist --check` that passed while xschem could not open
  an include (#10785) -- which can leave an instance wired to the wrong ports
  -- went by without a word. The whole merged stdout+stderr of every launched
  command is now read for the line `klt netlist` prints, with the default
  text format or `--format json` and behind a wrapper such as `make`, and the
  live `--format json` result carries each file once as an additive `warnings`
  list of `{code, file}` on the check, a passing check included:
  `"warnings": [{"code": "include_not_opened", "file": "design/amp2.txt"}]`.
  `--format text` prints one row per warning under the check's line, and
  `--attest --check` now prints a passing check that carries one. The ledger
  records the warnings with the outcome, so a check served from
  `$KLT_SIGNOFF_ATTEST_LEDGER` -- through `--record-run`, an earlier
  `--attest` or a pass `--retry-failed` carries -- reports the same ones, and
  `klt signoff --record-run` reports them too; an entry written before this
  change names none and reports none. The field is live-only, like
  `output_tail` and `duration_s`: an include that exists only where the
  simulation runs is legitimate, so `status`, the exit codes and the `-o`
  envelope are unchanged.
