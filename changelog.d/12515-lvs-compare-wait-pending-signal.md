- **A signal to a `klt lvs` run waiting on a compare under `options.compare_timeout_s` no longer waits for the next heartbeat to act** (#12515).
  The caller waited for the result in one poll per heartbeat, and CPython runs
  a Python-level signal handler only from the eval loop, so one tripped just
  before that poll, or taken by another thread of the host, was deferred until
  the poll returned: up to 30 s at the default heartbeat. A `SIGTERM` whose
  handler ends the host left the compare's supervisor and worker holding the
  host's stdout and stderr open for that long. The caller now re-enters its
  wait every 0.25 s; the heartbeat lines, the deadline and the `inconclusive`
  report are unchanged.
