- **`klt erc --format text` shows a control character in a layout label, a
  spec name or a path as an escape** (#10761). The text output printed
  names as they were: a line break in a name started a new row, and an
  escape code reached the terminal. One of these names comes from the
  layout -- the gate row prints the gate's net name, which is the label
  text -- so a GDS file alone could forge an `erc_status: clean` and an
  `erc_findings: 0` row over the real ones, with an ordinary spec. Every
  name, path and reason from the layout, the spec or the caller is now
  shown on the one line it is printed on, each C0, DEL and C1 character as
  the escape `repr` gives it (`\n`, `\x1b`): the `file:` and `spec:` rows,
  a gate's label, its exemption's net names, a level's and a remedy
  target's stackup name, the `gate_role` and `antenna_summary` rows, a
  disclosure's reason and undeclared classes, the declared nets and the
  roles they own, a finding's subject and description with each island's
  layer, the `erc_skipped` rows, and the `spec:` row of
  `--validate-spec`. A name a description quotes through `repr()` keeps
  the form it had. Text for names without a control character, JSON output
  and exit codes are unchanged.
