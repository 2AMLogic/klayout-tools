- **Every `klt` verb refuses a Magic layout as input** (#10749). A Magic
  file does not state its unit; KLayout's reader defaults it to 1 µm, so a
  file written at another unit read at a size 10 to 100 times too large with
  exit `0` and no message, and `klt drc` could pass a layout that should
  fail. A Magic input now exits `1` with `Magic input is not supported: ...`
  and says to export GDSII from Magic. The refusal follows the file's
  content, not its name: the same bytes named `.gds`, or gzipped, are
  refused, and a GDSII or OASIS stream named `.mag` is read. `--backend
  batch` refuses it before anything is uploaded, since the runner's `klt`
  may be older. GDSII and OASIS input are unchanged.
