- **`klt sim --resume` escapes and bounds the engine identity in its discard notice**
  (#10359). When a local `ngspice` checkpoint was recorded under another
  executable, the `klt sim: notice: --resume discarded ...` line on stderr
  printed the recorded path, sha256 and `--version` banner exactly as
  `checkpoint.json` held them, so an edited file could put raw ANSI
  sequences or a forged `klt sim:` line on stderr, or a megabyte of path in
  one notice. Each recorded field, and the resolved executable's, is now cut
  to 300 characters (a longer one ends in `...`) and shown with every control
  character as its `repr` escape, as `klt signoff --attest` already does: one
  printable line. Which corners are reused, the rerun and the JSON report are
  unchanged.
