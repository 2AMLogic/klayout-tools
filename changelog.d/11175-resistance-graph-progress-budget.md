- **A long `--resistance-graph` pass can be watched and bounded** (#11175).
  The progress heartbeat of `klt extract` now names the net the graph is on,
  with its terminal and node counts, and `klt pex --resistance-graph` prints
  the same heartbeat when stderr is not a TTY. The new
  `--resistance-graph-max-net-seconds` option (both verbs) gives each net a
  wall-time budget: a net that runs out keeps the legacy resistance with the
  diagnostic code and `fallback_reason` `graph_time_budget_exceeded`, and the
  other nets are still solved. Which nets run out can vary between hosts;
  `klt pex --attach` repeats the choices its `--submit-only` run recorded.
