- **`klt rescale` refuses Magic output instead of dropping every sub-cell
  file** (#10742). An `-o` name that selects KLayout's Magic writer
  (`out.mag`, `out.MAG`, `out.mag.gz`) exited `0` and left only the file `-o`
  names, which still referred to sub-cells that were never written. A Magic
  file also does not store the database unit, so the copy could not carry
  `--dbu`. The command now exits `1` with the error envelope before it reads
  the input, and leaves the output directory unchanged. Magic input with
  GDSII or OASIS output is unaffected.
