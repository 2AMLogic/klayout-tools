- **CI: `Tests (gate)` no longer checks out the repository** (#11671): the
  verdict reads only the five `needs`/event inputs, so it is now the `run:`
  script of the job's one step instead of `scripts/ci-test-gate.sh`, a file
  the job had to fetch before it could report. PR #11499's CI run
  52233942202 (attempt 1, 2026-12-28) had all four Python shards and Lint
  green and still lost the required check when the shallow fetch never
  returned: the two-minute checkout bound from #11566 fired it as a named
  `failure` instead of a `cancelled` job, but the verdict step was still
  `skipped`, so only a rerun could report. With no fetch in the job there is
  nothing a stalled one can block. The verdict rule is unchanged -- passing
  legs and coverage, a PR's intentionally skipped coverage, or a covered
  push; everything else fails closed -- and `tests/test_ci_test_gate.py` now
  runs the workflow's exact `run:` text from an empty directory.
