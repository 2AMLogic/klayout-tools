- **`klt synthesize` names the sources its top does not use, and pins the
  order of its sources** (#10945, additive — `schema_version` unchanged). A
  request could list a source whose modules `hierarchy` removes and the
  report said nothing, although which sources are named, and in what order,
  moves the mapped netlist of the modules that stay. The response's
  `sources_unused` now lists such sources in request order, each a
  `{path, scope}` envelope (`scope: "request"` for a source the request
  spelled relatively). It is `[]` when nothing is unused or the run's log
  establishes nothing, and it makes no claim about a blackbox-only source, a
  source another one `` `include ``s, or any source of an `sv2v` run. A
  multi-source report also records `provenance.input.ordered_content_hash`,
  the source bytes in request order; `provenance.input.content_hash` is
  unchanged. `klt synthesize --check` compares the pin as a seventh row, so
  the same files in another order read `drifted` where they used to read
  `match`; a report recorded before the pin still reads `match`, with a
  `skipped[]` row saying the source order was not verified. `--rerun` reports
  an order change on the pin even when the mapped netlist is identical.
  `--format text` prints `sources_unused: ...` when something is unused.
