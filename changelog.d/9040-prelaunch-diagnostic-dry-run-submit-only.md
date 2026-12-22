- **`klt sim` reports the pre-launch request-feature finding on the two
  documents that still dropped it** (issue #9040, additive — no
  `schema_version` change): under `batch.runner_version_check: "warn"` a
  deck-list `--dry-run --backend batch` report printed the warning to stderr
  but carried no `diagnostics[]`, and a corner `--submit-only` payload — one
  job or `--hosts` sharded — dropped it, although the blocking run, a corner
  `--dry-run` and the deck-list `--submit-only` payload report it. Both now
  carry the same top-level `diagnostics[]` entry a corner `--dry-run` report
  does (`batch_runner_request_feature_predated`, `source: "manifest"`), and
  only when there is a finding: a report or payload with nothing to report
  keeps its exact shape. See `docs/cli/sim.md`, "Request-feature capability
  check".
