- **A progress line and its newline go out in one write** (#12196). Two
  writers, such as the heartbeat thread and its forked fallback, could run
  their lines together on a write-through stderr file (`PYTHONUNBUFFERED=1`).
  With no stderr at all, a progress line is now dropped rather than printed to
  stdout.
