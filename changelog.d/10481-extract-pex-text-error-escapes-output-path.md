- **`klt extract` and `klt pex` now show a `-o` path's control characters as
  visible escapes in a `--format text` write error** (#10481): when the
  netlist could not be written, the text error line named the output path
  raw, so an ESC in the path drove the terminal and a newline in it split
  the line. The path now shows every C0, DEL and C1 character as the escape
  `repr` gives it (`\x1b[31m`, `\n`), on the one `klt <command>: ...` line,
  and so does the copy of it KLayout respells in its own part of that
  message; a path with nothing to escape keeps its spelling. This holds for
  `klt pex --extract-only` and for the combined netlist a `klt pex` run with
  two or more `--top` writes. The JSON envelope's `error.message` and the
  exit status are unchanged.
