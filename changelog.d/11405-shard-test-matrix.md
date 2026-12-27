- **CI: the Python test matrix is sharded** (#9369, #11405): a merge group runs
  Python 3.12 (with coverage) in four shards and 3.10, 3.11, 3.13 and 3.14 in
  two each; a pull request runs 3.10 and 3.12 in two each; the daily run stays
  unsharded. Shards split the suite by test file (`KLT_TEST_SHARD=k/N`,
  `tests/_sharding.py`). A new `Tests (coverage)` job combines the 3.12 shards'
  coverage, applies the unchanged floors and publishes the same
  `coverage-report` artifact; a missing or failed shard fails it. `Tests (gate)`
  now requires that job too, except on a pull request, which collects no
  coverage.
