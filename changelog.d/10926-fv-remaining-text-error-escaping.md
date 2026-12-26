- **`klt functional-verification` shows the control characters of eight
  more values a `--format text` error names as visible escapes** (#10926):
  #10824 left the `--mutations`, `--base-dir`, `--outdir`, `--pdk` and
  `--pdk-root` options, the `options.initial_state` netlist path, the
  `testbench.command` working directory and inputs, and the state elements an
  initial-state shim cannot drive printing raw in an error message, so a
  line break in one split the error line into one that read like a
  `status: pass` row of klt's own, and an ESC in one drove the terminal. The
  CLI now hands each path option to the error line as it was given it and as
  the absolute path a message quotes it resolved to, and the errors name the
  netlist path, the command directory, the inputs and the state elements
  they interpolate; an initial-state diagnostic whose message may hold a
  quote read from the netlist carries its message whole. Each shows every
  C0, DEL and C1 character as the escape `repr` gives it, on the one line.
  Ordinary paths and names keep their spelling; the JSON `error.message`
  and the exit status are unchanged.
