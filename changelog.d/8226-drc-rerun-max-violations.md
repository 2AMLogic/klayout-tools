- **`klt drc --check --rerun` replays a capped report's `--max-violations`
  cap** (#8226, 2026-12-01, both engines, no JSON field added —
  `schema_version` unchanged). A report whose `violations[]` was truncated
  by `--max-violations N` could never re-verify: the replay ran uncapped, so
  an unchanged layout and deck always drifted on `violations`,
  `violations_truncated` and `violations_serialized` (exit `3`). Both
  engines already record the cap when it bites (`violations_truncated:
  true` with `violations_serialized == N`, `0` included), so the rerun now
  replays `violations_serialized` as the cap; a report without the pair
  replays uncapped as before, and a malformed pair is an exit-`1` error.
  Real drift still shows: a changed total behind identical first markers, a
  total falling to `N` or below, and a moved serialized marker all exit `3`.
  The recorded `top`, cap and negative control are now assembled once
  (`shared_rerun_kwargs`) for both engine branches. `--max-violations` with
  `--check` (cheap or `--rerun`) is now an exit-`1` error like `--rules`,
  `--waivers` and `--tile`, instead of being silently ignored.
