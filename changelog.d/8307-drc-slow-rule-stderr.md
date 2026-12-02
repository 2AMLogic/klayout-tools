- **`klt drc` (curated engine) reports each slow rule on stderr** (#8307,
  2026-11-30, no JSON change — `schema_version` unchanged): the default
  curated deck checks every rule against the whole layout flattened per top
  cell, so on a ~100 k-placement macro it neither finished in 51 minutes nor
  printed anything — indistinguishable from a hang. A rule that took 5 s or
  more now prints one line to stderr as it finishes, `drc: rule <id> took
  <n>s`, so a long run shows progress and a run that stalls is narrowed by
  elimination (the last line plus the deck's fixed rule order). stdout and
  the JSON report are untouched — elapsed times are not reproducible, and a
  committed report must still replay to `match` under `--check --rerun` — so
  a run with no slow rule is byte-identical to before. The line is progress,
  not a warning, and prints live under `--format json` rather than being
  deferred. `docs/cli/drc.md` gains a "Large layouts" note with the measured
  `librelane-ci-designs` rows (53 k top-level placements: 143 s; 105 k:
  unfinished at 51 min, while `--engine klayout` with the PDK deck took
  282 s) and the guidance to prefer `--engine klayout` above roughly 50 k
  top-level placements; `--tile` does not address size.
