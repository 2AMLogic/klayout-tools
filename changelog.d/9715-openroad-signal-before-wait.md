- **`klt place-and-route` and `klt sta` act on Ctrl-C, SIGTERM and SIGHUP while OpenROAD is still running, even when the signal lands just as the driver starts waiting** (#9715).
  The driver waited for a stage in one unbounded call, and CPython defers a
  Python-level signal handler tripped just before a blocking syscall until that
  call returns, so such a signal went unnoticed until the engine exited on its
  own: the container was not killed and `invocation.json` stayed `running`.
  The driver now waits one second at a time and waits again while the stage
  runs. No stage timeout was added: a long stage keeps its own exit status and
  complete `stdout.log` / `stderr.log`, and the `timed_out` and `interrupted`
  outcomes are unchanged.
