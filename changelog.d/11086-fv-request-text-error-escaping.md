- **`klt functional-verification` shows the control characters of ten more
  values a `--format text` error names as visible escapes** (#11086): #10926
  left the `root`, `variant` and `cell_library` of the request's `pdk` block,
  an `options.includes` entry, the `options.sdf` file path and the `scope`
  entry and `request.sources` strings a `--mutations` run's `scope` error
  lists printing raw in an error message, so a line break in one split the
  error line into one that read like a `status: pass` row of klt's own, and an
  ESC in one drove the terminal. The PDK lookup, include and SDF errors now
  carry their message whole -- a flat install's variant, its root's basename,
  included -- the `scope` error the strings it lists, and each shows every C0,
  DEL and C1 character as the escape `repr` gives it, on the one line. A PDK
  install that a `request.pdk.root` named and the lookup did not find is
  labelled `request.pdk.root`, no longer as the `--pdk-root` flag the caller
  did not pass; a root from the flag keeps its label. Ordinary paths and names
  keep their spelling, and the JSON `error.message` and the exit status are
  unchanged but for that label.
