- **`klt render` gains `--exclude-cells GLOB` and `--exclude-datatypes INT[,INT...]`
  to declutter post-fill full-die streams** (#9381; `klt render`
  `schema_version` unchanged, two additive fields). Dummy-fill cells
  (`*_fill_cell`, `METAL*_FILL`, `COMP_FILL`) and fill datatypes paint the core
  as an opaque wash in `overview.png`, hiding macros and routing. Both flags are
  repeatable and display only: the stream is read once into memory, the matching
  cells (with every instance of them and every cell reachable only through them)
  and datatypes (every shape, any layer, all cells) are removed from that copy,
  and the images are rendered from it — the input file is byte-identical after
  the run. `--exclude-cells` uses `fnmatch` semantics, case-sensitively, against
  the cell name; a glob matching no cell removes nothing. `--exclude-datatypes`
  takes one non-negative integer or a comma-separated list per value. The JSON
  report echoes both as `exclude_cells` (the globs as given) and
  `exclude_datatypes` (the integers as given), each `[]` when the flag was
  omitted; the text format prints them only when given. `layers[]` still
  describes the stream on disk — shape counts included, and a layer whose shapes
  were all excluded still renders, blank — like `--no-labels`; select layers
  with `--layers` to skip those PNGs. Refusals exit `1` through the standard
  error envelope: a blank glob, a non-integer or negative datatype, a glob
  matching the `--top` cell, or one matching every top cell. Without the flags
  the output is unchanged. Under the hood the filtering happens in a standalone
  `klayout.db` layout before `LayoutView.show_layout()` hands it to the view:
  on the pinned klayout, editing the layout of an already-loaded view deletes
  unreliably (the active cell segfaults, other cells leave stale geometry), and
  `delete_cell` alone would promote an abandoned child to a top cell. To respect
  the per-file size ratchet, that logic lives in `klayout_tools.render_exclude`.
  Documented in [`docs/cli/render.md`](docs/cli/render.md) ("Excluding fill").
