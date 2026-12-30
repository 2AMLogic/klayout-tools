- **`klt sim` refuses repeated `tran` steps over a lossless transmission
  line** (#12201). On ngspice-47 a second transient of a circuit with a `T`
  element can segfault, and an `analysis_steps[]` corner then reported only
  `engine_killed`. Such a request now fails before any engine launch or
  off-host submission with `error.code: "tline_repeated_tran"`. Declare
  `reset: true` on each later `tran` step, restating its `alter`s, or use one
  request per transient. This also refuses short repeats that happened to
  survive.
