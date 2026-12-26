- **`klt extract` and `klt pex` show the control characters of a `--deck`,
  `--pdk` or `--pdk-root` value as visible escapes in a `--format text` error
  from the PDK resolution step** (#10852): with `--pdk` or `--pdk-root` given,
  the unknown-deck and PDK-not-found errors are raised before the places
  #10766 and #10778 fixed, and printed the value raw, so a line break in it
  split the line into one that read like a `klt extract: ...` line of klt's
  own. The text line now shows every C0, DEL and C1 character as the escape
  `repr` gives it. A name with nothing to escape keeps its spelling. The JSON
  envelope's `error.message` and the exit status are unchanged.
