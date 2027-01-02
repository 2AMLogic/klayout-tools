- **`klt sim --corner ID` runs only the named units of a plain sweep**
  (#12548). Repeat the flag with exact IDs from `--dry-run` on the same
  request. Selection preserves the request identity, Monte Carlo sample
  indices and seeds. Reports show which units ran and the full grid size,
  including when you attach to one job of a split selection. Unknown,
  excluded or repeated IDs fail before launch. Use `--shard` or `--units`
  separately from `--corner`. A single selected unit runs locally under
  the `KLT_SIM_BACKEND=batch` default unless you explicitly choose a backend.
  `--regrade` and `--compare-decks` keep their existing `--corner` behavior.
