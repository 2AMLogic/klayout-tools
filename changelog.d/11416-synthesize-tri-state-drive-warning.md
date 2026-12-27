- **`klt synthesize` warns when a tri-state drive may lose its output
  enable** (#11416, an additive `warnings.by_category.tri_state_drive`
  entry — no other report field changes). Yosys prints "only limited
  support for tri-state logic" with a source prefix
  (`tri.v:2: Warning: ...`), so the `Warning: ` scan that feeds `warnings`
  never counted it, and `assign bus = oe ? data : 8'bz;` synthesized to
  `assign bus = data;` — `oe` unused, the bus driven unconditionally — under
  a `status: "ok"` report whose only warning was `timing_unavailable`. The
  diagnostic is keyed on that engine line rather than on the netlist or the
  RTL, so it still appears when the written netlist has no `z` literal left
  and for an `inout` bus exactly as for an `output` one, while a disabled
  branch replaced by a constant (`8'b0`) stays silent even with the original
  tri-state expression left in a comment. Its text explains that the
  high-impedance behaviour or output enable may be discarded and points at
  the workaround: synthesize the logic below a tri-state wrapper and keep
  the external tri-state driver in the wrapper, outside the standard-cell
  synthesis run. Automatic tri-state cell mapping is out of scope.
