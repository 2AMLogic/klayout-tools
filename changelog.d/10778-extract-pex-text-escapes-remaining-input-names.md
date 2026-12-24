- **`klt extract` and `klt pex` show the control characters of four more
  input names as visible escapes in a `--format text` error and in the
  `parasitics_nets:` row** (#10778): #10766 left four places that printed a
  name raw, so a line break in it split the line into one that read like a
  `klt extract: ...` line of klt's own, and an ESC in it drove the terminal.
  They are the unknown `--deck` of `klt pex`, on a real run and on a dry
  run, and of `klt extract --parasitics`; the netlist a `klt pex` testbench
  request names, which is read from inside the request file and not from the
  command line; the layout the runset engine cannot read; and the
  `parasitics_nets:` row of `klt extract --parasitics`, which echoes
  `--parasitics-net` on a run that exits 0. Each now shows every C0, DEL and
  C1 character as the escape `repr` gives it, on the one line it is printed
  on, and so does the copy of it KLayout's own read error repeats. A name
  with nothing to escape keeps its spelling. The JSON envelope's
  `error.message`, the report's `parasitics_nets` and the exit status are
  unchanged.
