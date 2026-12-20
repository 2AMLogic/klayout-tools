- **`klt sim` step expressions can read a subcircuit's branch current**
  (#10022). A step-scoped `expr` may now name ngspice's own branch-current
  vector: `<name>#branch` for a top-level source or inductor, and
  `<type>.<scope>.<name>#branch` for one inside a subcircuit instance (for
  example `-v.x1.vsense#branch[0]*1e6`). The two dots of that spelling made
  the `analysis_steps[]` reference parser read it as a three-part
  `<step>.spectrum.<vector>` reference and refuse the request at validation,
  so a bench had to derive the current from node voltages instead. The
  `#branch` suffix now marks the token as a simulator vector and it reaches
  the deck untouched, indexing, unary negation and scaling included. For an
  `op` step on ngspice 42, omit `[0]` because it rejects indexing a length-one
  vector. The same index works on a multi-point sweep. A step or measurement
  name can never contain `#`, so a step whose name shares the
  vector's leading segments (`v.x1`) does not capture it. Ordinary
  `<step>.<measurement>` and `<step>.spectrum.<vector>` references, their
  validation errors and `v(<node>)` arguments are unchanged. The vector is
  read in the step whose solve produced it; a derived (top-level) `expr` still
  runs in a fresh plot and must go through a `<step>.<name>` result.
