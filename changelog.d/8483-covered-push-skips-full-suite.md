- **CI: a push to `main` whose commit already passed its merge group no longer
  repeats the full suite** (#8483, 2026-12-01): a new fail-closed probe
  (`scripts/ci-merge-group-coverage.sh`) asks the forge for a
  `completed`/`success` `merge_group` run of the push's own SHA; when one
  exists, every `ci.yml` job except `lint` (which keeps the live canary read,
  ruff and the ratchets) and the `tt-corpus-sample.yml` sample are skipped,
  with a `::notice::` naming the covering run. A direct push, a failed or
  still-running group run, or an API error runs everything as before. A daily
  scheduled `ci.yml` run keeps the main-scoped caches warm, and the
  wall-clock budget's baseline now reads `merge_group` runs (the
  `rolling_window.baseline_branch` budget key and `--baseline-branch` flag are
  retired). Required contexts on PRs and merge groups are unchanged.
