- **CI: a `Tests (gate)` aggregator check** (#9367): a new fail-closed job in
  `ci.yml` reports one stable check for the whole `Tests (Python x.y)` matrix
  (`scripts/ci-test-gate.sh`). It passes only when every test leg succeeded,
  or when a probe that itself succeeded found the commit already verified by
  its merge group (#8483); a failed, cancelled or uncovered-skipped matrix
  fails it. The per-version `Tests (Python 3.10)` to `(3.14)` names and every
  other job are unchanged. Requiring `Tests (gate)` in the `main` ruleset in
  place of the per-version contexts is an operator step, and is what unblocks
  the PR-matrix narrowing in #9369.
