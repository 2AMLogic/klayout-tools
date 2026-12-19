- **`klt render` without `--top` draws every top cell of a multi-top
  stream, as `docs/cli/render.md` has documented** (issue #9419, 2026-12-08;
  no JSON field is added, removed or renamed, `schema_version` unchanged):
  `LayoutView.load_layout` leaves the view's one cellview addressing a
  single top cell, so a stream with several tops rendered that cell alone --
  the others were absent from `overview.png` and from their per-layer PNGs
  while `layers[]` still counted their shapes, and `actual_extent` described
  only the cell drawn. The view is now shown an in-memory copy of the stream
  in which one synthetic wrapper cell instantiates every top, so
  `overview.png`, every per-layer PNG and `actual_extent` cover them all, on
  every fit path (`--fit geometry` and `--margin-um` frame their union) and
  under `--lyp`. The stream on disk is never written and the wrapper appears
  in no JSON field. A single-top stream and a `--top` render keep the path
  they had, byte for byte; a caller that wants one top cell framed on its
  own passes `--top`.
