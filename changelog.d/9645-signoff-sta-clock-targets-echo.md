- **`klt signoff` now shows the clock period each cited `klt sta` corner was timed at** (#9645, 2026-12-10).
  A spec that ratifies a different target frequency per corner is expressed in the `klt sta` request (a
  `period_ns` corner map, #5240), and signoff already graded every corner's slack at that corner's own period; but the
  verdict never said which period that was, so a reviewer could not tell a per-corner run from a scalar-period one.
  The `sta` check `detail` and every `sta` citation `detail` (including item 5's) now carry `clock_targets`, the cited
  envelope's top-level echo (map-form `period_ns` where per-corner), and `corner_clock_targets`, each corner's
  resolved `clock_targets`. Both are additive and disclosed only, never graded; a key is omitted when the envelope
  has none, so envelopes written before the echo render exactly as before. No new `klt signoff` flag, waiver or scope
  input: per-corner targets stay a `klt sta` request concern, documented in `docs/cli/signoff.md`.
