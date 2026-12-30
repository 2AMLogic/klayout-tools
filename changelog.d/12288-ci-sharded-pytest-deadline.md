- **CI: sharded test legs get a 60-minute pytest deadline** (#12288). The
  deadline rises from 2700 s to 3600 s and the job timeout from 90 to 100
  minutes, so a runner 1.5x slower than the slowest leg's median no longer
  fails the leg. The wall-clock ceilings of the two pull-request-only Python
  3.12 shards rise from 2800 s to 4200 s to match.
