- `klt sim` pins a lone ngspice worker to one thread when the executing
  host's one-minute load average exceeds its logical CPU count (#11849).
  Corner runs, fail-fast probes, and deck lists use the same rule. The
  report records the launch pin in `environment.threads_per_worker`.
  Set `options.threads_per_worker` to choose a count independent of load.
