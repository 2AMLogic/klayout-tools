- **`klt erc` shows a control character in a stderr warning or error line
  as an escape** (#10771). The warning and the errors on stderr printed
  names and paths as they were: a line break in one started a new line, and
  an escape code reached the terminal. One of these names comes from the
  spec -- the antenna-table warning names each `stackup[].name` -- so a
  spec could print an `erc_status: clean` and an `erc_findings: 0` line of
  its own next to the real report. Now each name in the warning, and each
  path, cell and deck name an error line names, stays on the one line it is
  printed on, each C0, DEL and C1 character shown as the escape `repr`
  gives it (`\n`, `\x1b`): the layout, spec, report and `--pnr-response`
  paths, `--top`, `--deck`, the `spec '<path>'` form of a validation error,
  and under `--check --rerun` the `file`, `spec`, `top` and deck a
  committed report recorded. A name a message shows through `repr()` keeps
  the form it had. Text for names without a control character, JSON output
  and exit codes are unchanged.
