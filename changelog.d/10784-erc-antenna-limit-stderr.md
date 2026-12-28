- **`klt erc` shows the stackup names in an unknown `antenna_limits[].layer`
  error as escapes** (#10784). When a spec's `antenna_limits[].layer` named
  no `stackup` entry, the error listed the stackup names as they were: a
  line break in one of them started a new stderr line, so a spec could add
  an `erc_status: clean` and an `erc_findings: 0` row beside the real
  error, and an escape code reached the terminal. Each listed name now stays
  on the one line the error is printed on, each C0, DEL and C1 character
  shown as the escape `repr` gives it (`\n`, `\x1b`), on a run, under
  `--validate-spec` and under `--check --rerun`. The rejected value keeps
  the form `repr()` gives it. Text for names without a control character,
  JSON output and exit codes are unchanged.
