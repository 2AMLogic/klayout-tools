- **`klt route`, `klt clip` and `klt gen-compose` refuse Magic output instead
  of rewriting or emptying existing Magic files** (#10753). `klt cut` and
  `klt fill` refuse an output name that selects KLayout's Magic writer
  (#10748); these three verbs still handed it to the writer. A Magic layout
  is one file per cell, which KLayout writes beside the output path under
  each cell's own name, so the write reaches files the output never named.
  With the output beside an unrelated Magic design (`CHIP.mag`, `A.mag`,
  `B.mag`), `klt route` exited `0` with `status: "clean"` and rewrote all
  three, given a GDSII input carrying Magic's `lambda` metadata, and with any
  other input exited `1` leaving a 0-byte file at the output; `klt clip in.gds
  --cell CHIP -o src/CHIP.mag` and `klt gen-compose` with `options.output:
  src/A.mag` exited `1` and emptied the existing file of that name. An output
  name that selects Magic output (`out.mag`, `out.MAG`, `out.mag.gz`, in any
  directory) now exits `1` with the same single error envelope on stderr
  before any input layout is read, and changes no file and creates none,
  including a `.mag` output that already exists. GDSII and OASIS output, the
  `klt gen-compose` default `<cell_name>.gds`, and a `klt route` dry run are
  unchanged, and an output name KLayout does not resolve still writes GDSII.
  This is a behaviour change for `klt route`, whose Magic output exited `0`.
  No JSON field was added, renamed or retyped.
