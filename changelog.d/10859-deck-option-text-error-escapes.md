- **`klt extract` and `klt pex` show the control characters of a
  `--deck-option` key and value as visible escapes in a `--format text`
  error** (#10859): the message for an entry a deck refuses interpolated the
  key or the value as given -- an unknown key, a `poly_res` or `mim_option`
  value that is not one of the deck's, a `parasitic_corner` the RC table has
  no style for -- and each place that re-raised it as a `klt extract` error
  carried the deck name alone, an input #10766 left. So an ESC in a key or a
  value drove the terminal and a line break in it split the line into one
  that read like a `klt extract: ...` line of klt's own: with and without
  `--pdk`, and on a `klt pex --dry-run`. Each error now carries every key and
  value of the options it resolved beside the deck name, and the text line
  shows every C0, DEL and C1 character as the escape `repr` gives it, on the
  one line. An entry with nothing to escape keeps its spelling. The JSON
  envelope's `error.message` and the exit status are unchanged.
