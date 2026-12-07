- **`klt sim` says when a transient failed at startup rather than mid-run**
  (#9182). A corner whose engine log shows `Warning: source stepping failed`
  followed by `Error: Transient op failed, timestep too small` in the same
  transient analysis now carries a `timestep_too_small` message explaining
  that ngspice never found the initial operating point, so the analysis
  produced no result past `t = 0`, and pointing at `environment.engine_build` to compare the
  engine build with a run of the same deck known to start. Previously the
  message was the generic abort text, indistinguishable from a circuit that
  really does not converge. No code, severity or structured field changes,
  and an abort at positive simulated time keeps its existing message.
  An earlier operating-point failure is attributed to its own analysis.
  Diagnostic only: restoring that transient's startup on the batch image
  stays open in #9182.
