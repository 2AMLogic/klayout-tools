- **`klt cut` and `klt fill` refuse Magic output instead of rewriting the
  input's cell files** (#10748). A Magic layout is one file per cell, and
  KLayout writes each cell file beside the path `-o` names, under the cell's
  own name. With `-o` in the input's directory those were the input's own
  files: `klt cut src/TOP.mag --remove-layer 1/0 -o src/CUT.mag` exited `0`
  and left `src/TOP.mag` without the shapes the rule had removed and
  `src/SUB.mag` rewritten. `klt fill` did the same and, with `-o` naming one
  of the input's cell files, overwrote that input, although its help says
  the input is never modified. An `-o` name that selects KLayout's Magic
  writer (`out.mag`, `out.MAG`, `out.mag.gz`) now exits `1` with one error
  envelope on stderr before the input is read, and leaves the output
  directory as it was. `klt fill --rules` refuses the same names. This is a
  behaviour change: Magic to Magic in another
  directory, which exited `0`, now exits `1`, because that result was not a
  faithful copy either -- `klt cut` dropped the input's `tech` line, and
  `klt fill` moved its squares onto Magic's grid, where separate squares
  read back merged. For a Magic input, export GDSII from Magic first (#10749).
  An output name KLayout does not resolve still writes GDSII. No JSON field
  was added, renamed or retyped.
