- **`klt cut` and `klt clip` refuse an OASIS output with a cell wider than OASIS can carry, before writing** (#10539).
  A rectangle 2,200,000,000 dbu wide at 0.001 µm, copied or clipped to
  `.oas` or `.oas.gz`, used to exit 0, replace the output and read back with
  other corners; an 8-dbu box at the int32 minimum came back as a stream
  KLayout cannot read. Each now exits 1 with one error envelope naming the
  output, the cell and the shape on stderr, empty stdout and the output path
  untouched. The rule is the one `klt draw` (#10531) and `klt rescale`
  (#10534) apply, now held by the shared writer over every cell of every
  OASIS stream a `klt` verb writes, so `klt fill`, `klt gen` (its
  `--pdk-pcell` output included), `klt gen-compose`, `klt route`,
  `klt place-and-route`'s merge and `klt lvs`' label-scoped copy are covered
  the same way. It is deliberately conservative: a region clip that happens
  to read back exactly is refused too. GDS2 output is not affected.
