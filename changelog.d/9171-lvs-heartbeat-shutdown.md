- `klt lvs` now waits for a responsive heartbeat thread to stop before the
  next timed compare pass forks. A stalled stderr write can delay shutdown
  by up to 250 ms (#9171).
