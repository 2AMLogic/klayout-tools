- **`klt signoff` refuses `--cwd` and `--timeout-s` with every mode but
  `--record-run`** (issue #9121, behavior fix — no JSON shape change): the
  two options #8481 added describe the command `--record-run` launches, but
  no other mode rejected them, so `klt signoff --describe-grader --cwd
  /nonexistent --timeout-s 7` printed the grader description and exited `0`
  while dropping both. Any other mode now exits `2` with a usage error naming
  the supplied option and `--record-run` (error envelope on stderr, nothing
  on stdout) before it reads an input, so `--diff-reports`, `--repin` and
  `--attest` report the stray option ahead of a missing input file. An
  explicit `--cwd .` or `--timeout-s 0` counts as supplied; `--record-run`
  itself is unchanged: omitted options still mean the repository root and
  `1800` seconds, and its own validation of an explicit value still applies.
