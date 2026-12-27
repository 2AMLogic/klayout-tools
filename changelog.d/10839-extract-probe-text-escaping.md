- **`klt extract` shows the control characters of a name the layout carries
  as visible escapes in its text output** (issue #10839). The `--probe` rows
  printed the probe name and the net it found raw, and so did the other rows
  that print such a name: `top:`, a resistance path's endpoints, nodes and
  reason, the `substrate_spreading`, `mom_crosscheck` and `mom_rlc_override`
  net, a matched group's names, a subcircuit's cell, pin names and
  `instance_line`, a hierarchy cell and its pins, the `def_pin_promotion` pin
  names, the `net_names_from_lvs` rows and each `warnings:` entry. A layout
  label holding a line break therefore added a line that read as a real
  result -- a `probe` row putting a gate on a net it is not connected to --
  and an escape code reached the terminal, on a planar and on a FinFET deck
  alike. Each name now goes through the shared `escaped()` helper on its
  own: every C0, DEL and C1 character, and the invisible format characters
  beside them, appears as the escape `repr` gives it (`\n`, `\r`, `\x1b`),
  on the line it was printed on. A name with nothing to escape keeps its
  spelling, printable non-ASCII included. The JSON report and the exit codes
  do not change.
