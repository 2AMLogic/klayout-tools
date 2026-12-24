- **`klt erc` shows a stackup name in a conductor footprint or anchor error
  as an escape** (#10818). Five spec errors printed a `stackup` name as the
  spec wrote it: a role's `expected_conductor_boxes` that is not a non-empty
  array of boxes, a malformed box of that role's, a box of that role's that
  exceeds the layout grid range or collapses on it, and an anchor box that
  overlaps no conductor of its role. A line break in the name started a new
  stderr line, so a spec could add an `erc_status: clean` and an
  `erc_findings: 0` row beside the real error, and an escape code reached
  the terminal. Each of these names now stays on the one line the error is
  printed on, each C0, DEL and C1 character shown as the escape `repr`
  gives it (`\n`, `\x1b`), on a run, under `--validate-spec` (the two
  validation errors) and under `--check --rerun`. A name a message shows
  through `repr()` keeps the form it had. Text for names without a control
  character, JSON output and exit codes are unchanged.
