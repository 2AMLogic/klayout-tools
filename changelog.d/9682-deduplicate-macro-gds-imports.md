- **`klt place-and-route` imports each hard-macro GDS once, however many
  placements declare it** (#9682): the DEF-to-GDS merge (the regular flow and
  `--from-def` share it) imported `macros[].gds` once per placement. KLayout
  merges same-named cells on read, so eight placements of one hierarchical
  master that each named the same GDS left eight copies of the master's and its
  leaf's direct shapes in the emitted stream (8,240 direct shapes in the
  reported master against the source's 1,030), while the instance count and
  bounding boxes stayed right.
  The merge now keys each macro GDS on its canonical path (a relative, absolute
  or symlinked spelling of one file counts once), imports the first
  declaration's path, and keeps distinct views in declaration order. Omitted
  `gds` fields, the standard-cell import, DBU handling and the
  `could not read macro GDS view` error are unchanged; no request or response
  field changes, no `schema_version` bump. Output from a request that
  repeated a macro `gds` now carries the source geometry instead of a multiple
  of it, so a committed merged GDS made that way will differ on regeneration.
