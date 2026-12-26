- **`klt extract` and `klt pex` show the control characters of a
  `--deck-option` key and value as visible escapes in a `--format text`
  error** (#10859): the message for an entry a deck refuses interpolated the
  key or the value as given -- an unknown key, a `poly_res` or `mim_option`
  value that is not one of the deck's, a `parasitic_corner` the RC table has
  no style for -- and each place that re-raised it as a `klt extract` error
  carried the deck name alone, an input #10766 left. So an ESC in a key or a
  value drove the terminal and a line break in it split the line into one
  that read like a `klt extract: ...` line of klt's own: with and without
  `--pdk`, on a `klt pex --dry-run`, on a `--check --rerun` replay of a saved
  report, and on a `--backend batch` run. Text diagnostics escape the rejected
  fields where the registry inserts them, so even overlapping options stay
  on one line; on batch, where the runner's diagnostic arrives as one string,
  all of it is escaped. An entry with nothing to escape keeps its spelling. The JSON
  envelope's `error.message` and the exit status are unchanged.
