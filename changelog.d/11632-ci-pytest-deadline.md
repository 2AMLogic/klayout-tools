- **CI: the `Tests (Python x.y)` jobs end pytest at a deadline** (#11632): the
  `pytest` step now stops a run still going at 45 minutes (sharded legs) or 80
  minutes (unsharded push and schedule) while the runner is alive to report.
  The red step names the tests that were still running, the memory, disk and
  load at that moment, and the thread tracebacks of every pytest process.
  The same figures are printed every 5 minutes while pytest runs. Three jobs
  had lost their hosted runner mid-pytest with no log; the cause is unknown.
