- **A large `klt power` IR solve converges, shows its progress and can be
  bounded** (#11561). The static solve now eliminates series and leaf nodes
  exactly before iterating and preconditions the remaining system with SSOR
  instead of Jacobi (still pure Python, still deterministic): a 399k-node
  single-pad grid converges to `1e-6` in about 5 minutes where the old
  iteration ran past 30, and the iteration count grows far slower with grid
  size. A solve running longer than 5 s writes its iteration count and
  relative residual to stderr every 10 s (`--no-progress` to silence it;
  stdout unchanged). The new `--max-ir-iterations` flag and
  `max_ir_iterations` spec key cap the iteration per component: an island
  that runs out is reported `unsolved_reason: "not_converged"` with `null`
  voltages, named in `warnings`, the rest of the report emitted, and the
  status never `pass`. A solve whose
  iteration leaves floating-point range (a load reachable only through infinite
  resistances) is now `not_converged` too, instead of `solved` with NaN
  voltages. The report's shape is unchanged.
