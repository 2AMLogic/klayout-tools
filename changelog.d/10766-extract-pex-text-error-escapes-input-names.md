- **`klt extract` and `klt pex` now show the control characters of an input
  name as visible escapes in a `--format text` error and in the
  `critical_nets:` row** (#10766): the text error line for a missing or
  unreadable layout, an unknown `--deck`, a missing `--top` cell, a missing
  `--deck-file`, a `--backend batch` layout, a `klt pex` testbench or
  `--reference-netlist`, or an unreadable `--attach` manifest printed the
  caller's name raw, so an ESC in it drove the terminal and a newline in it
  split the line into one that read like a `klt extract: ...` line of klt's
  own. #10481 and #10533 fixed the output paths; this is the input side. A
  name now shows every C0, DEL and C1 character as the escape `repr` gives
  it, on the one `klt <command>: ...` line, and so does the copy of it
  KLayout's or the testbench loader's own message repeats. A name with
  nothing to escape keeps its spelling. The JSON envelope's `error.message`
  and the exit status are unchanged.
