- **`klt pex --no-progress` silences the `--resistance-graph` heartbeat**
  (#11256). `klt pex --resistance-graph` prints `klt extract`'s heartbeat
  when stderr is not a TTY, so a caller that redirects stderr and reads it as
  one document could not separate a long run's heartbeat lines from its JSON
  error envelope. The new flag turns that heartbeat off; diagnostics and the
  error envelope still reach stderr, and exit status and results are
  unchanged. A `--submit-only` manifest does not record it.
