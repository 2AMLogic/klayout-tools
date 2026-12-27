- **`klt synthesize` warns when a tri-state drive may lose its output
  enable** (#11416, an additive `warnings.by_category.tri_state_drive`
  category — no other report field changes). Yosys has only limited support
  for tri-state logic, and `assign bus = oe ? data : 8'bz;` synthesized to
  `assign bus = data;` — `oe` unused, the bus driven unconditionally — under
  a `status: "ok"` report whose only warning was `timing_unavailable`. The
  diagnostic is read from the two places the drive is still visible before
  optimization: Yosys's own "only limited support for tri-state logic"
  warning, which its Verilog frontend prints source-prefixed
  (`tri.v:2: Warning: ...`) so the `Warning: ` scan behind `warnings` never
  counted it, and — for the `bufif`/`notif` primitive forms, which print
  nothing at all — the `$mux`/`$pmux` cells of the design right after
  `proc`, which the side evidence invocation behind `memory_mapping` now
  also dumps (a read-only pass; the memory evidence is unchanged).
  `tri_state_drive` counts drives, once each: every engine line, prefixed or
  bare, plus the dumped cells the log did not already account for, with one
  actionable representative that explains the enable may be gone and points
  at the workaround — synthesize the logic below a tri-state wrapper and
  keep the external tri-state driver in the wrapper. A disabled branch
  replaced by a constant (`8'b0`) stays silent even with the original
  tri-state expression left in a comment. Automatic tri-state cell mapping
  is out of scope. The warning-summary logic moved from `synthesize.py`
  into `synthesize_warnings.py` to keep that file within its size ratchet.
