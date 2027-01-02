- **`klt equiv` no longer stops at a stage-2 trace on which the outputs agree**
  (#12649). Under `yosys-sequential` the bounded search could return a trace
  where only an internal wire differed, such as an unread tied bit, and report a
  wrong gate as `inconclusive` although another trace within the same bound
  showed the output mismatch. Stage 2 now searches again for an output
  difference, in the time left of its budget. If there is none within the
  bound, the run stays `inconclusive` with `unproven_by_induction` and
  `counterexample: null` instead of the unusable trace. Under `request.reset`,
  an output that differs only while the reset is held no longer confirms a trace.
