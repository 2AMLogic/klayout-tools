- **`klt sim` measures the longest time a transient signal spends above (or
  below) a level through `measurements[].crossings`** (issue #9115, additive
  — `klt sim` `schema_version` unchanged): a transient `crossings` entry
  now accepts `"pulse_width"` in `crossings.reduce` and
  `"value_from": "pulse_width.max"`. The reduction is read inside the corner
  off the same two rawfile columns `crossings` already extracts — linearly
  interpolated where each excursion opens and closes, clipped to the
  `from`/`to` window and the sampled span, excursions open at either
  boundary included — so it needs no `analysis.linearize` resampling, has no
  event-count bound, and covers the whole window even when `crossings.max`
  truncates the returned edge list. It reports `n`, `min`, `max` and `mean`
  in seconds over the positive-duration pulses; `edge: "rise"` (the
  default) measures time strictly above the level and `"fall"` time strictly
  below it, while `"either"` is refused by name with the two valid choices.
  A window with no excursion reports
  `{"n": 0, "min": null, "max": 0, "mean": null}` — a gradeable 0 s, not an
  error — and a window entirely outside the sampled span is a
  `code: "measurement"` diagnostic. With `reduce` alone the entry still
  grades its crossing count; `value_from: "pulse_width.max"` makes the
  entry's `value` the longest excursion, so an existing `limits` /
  `spec_row` row bounds it in seconds even when the pulse count varies by
  corner. Existing `period`, `frequency` and edge-list behaviour is
  unchanged. On the `batch` and `remote` backends `crossings_pulse_width`
  is a mandatory runner feature (first release segment `0.10.1`): an older
  image is refused before launch, `runner_version_check: "warn"` included,
  and a same-segment development runner that accepts `period.mean` but not
  the new selector is refused by the worker's own dry-run probe. See
  `docs/cli/sim.md`, "Pulse width (`pulse_width`)".
