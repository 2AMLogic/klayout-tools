- **`klt drc --max-violations-per-rule N` keeps sample locations for every
  failing rule** (#12294). `--max-violations` takes the first N markers overall,
  so one dominant rule could hide every other rule's locations. The new cap
  keeps each rule's first N on `--engine curated` or `klayout` (request field
  `max_violations_per_rule`); counts, coverage and the verdict are unchanged, a
  truncated report records the cap, and `--check --rerun` replays it.
