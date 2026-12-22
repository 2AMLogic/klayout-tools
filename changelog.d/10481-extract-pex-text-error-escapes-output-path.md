- **`klt extract` and `klt pex --extract-only` now show a `-o` path's control
  characters as visible escapes in a `--format text` write error** (#10481):
  when the netlist could not be written, the text error line named the output
  path raw, so an ESC in the path drove the terminal and a newline in it split
  the line. The path now shows every C0, DEL and C1 character as the escape
  `repr` gives it (`\x1b[31m`, `\n`), on the one `klt <command>: ...` line; a
  path with nothing to escape keeps its spelling. The JSON envelope's
  `error.message` and the exit status are unchanged.
