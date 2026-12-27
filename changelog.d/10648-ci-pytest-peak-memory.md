- **CI: the `Tests (Python x.y)` jobs print peak memory** (#10648): the
  `pytest` step now runs through `scripts/ci-pytest-memory.sh`, which prints
  the runner's peak memory use and total memory after pytest's own output,
  whether the tests pass or fail. The step still exits with pytest's status.
  Five of these jobs lost their runner in three days with no log, and nothing
  recorded how close the jobs come to running out of memory.
