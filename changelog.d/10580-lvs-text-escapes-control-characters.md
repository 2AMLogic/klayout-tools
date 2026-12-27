- **`klt lvs` text output shows a control character in a netlist name as a
  visible escape** (#10580): the report printed device class, net and circuit
  names, paths and warnings raw, so an ESC in a reference netlist's class name
  drove the terminal and a newline forged a report line. Each line of a fresh
  run's report, local or batch, now shows every C0, DEL and C1 character as the
  escape `repr` gives it (`\x1b[31m`, `\r`, `\n`, `\x7f`). Text without control
  characters, JSON output and exit codes are unchanged.
