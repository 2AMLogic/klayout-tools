- **`klt extract` and `klt pex` now show the control characters of a `--spef`,
  `--subcircuit-output` or `--envelope-out` path as visible escapes in a
  `--format text` write error** (#10533): these three flags still printed the
  path raw, so an ESC in it drove the terminal and a newline in it split the
  line, as #10481 fixed for `-o`. For `--spef` and `--subcircuit-output` this
  holds both when the output directory cannot be created and when the file
  cannot be written. A path with nothing to escape keeps its spelling, and the
  JSON envelope's `error.message` and the exit status are unchanged.
