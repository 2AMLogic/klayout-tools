- **The three stream writers that bypassed the shared writer now refuse a database unit their output cannot carry** (#10527).
  #10381 made `write_layout` refuse such a unit, but `klt drc --engine
  klayout --top`, `klt lvs` with `layout.abstract_cells` on the
  `klayout-runset` engine, and `backannotate_def` call KLayout's writer
  directly. On an OASIS input at `1e-72` µm, the `--top` subtree copy and
  the abstract-cell input were written as GDS2 that reads back with a
  database unit of zero, and `backannotate_def` replaced its output with a
  stream like it. With labelled ports the abstract stubs overflowed first,
  so `klt lvs` exited 1 with a Python traceback. Each now refuses the unit
  before anything is written, naming it: `DrcError` before the deck is
  launched, a JSON error from `klt lvs`, and `ValueError` from
  `backannotate_def`, which leaves an existing output unchanged. A stream
  the deck or runset reads as the caller's own file is not checked.
  Ordinary layouts are written by the same calls and options as before.
