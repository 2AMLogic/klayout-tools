- **`klt sim` can require a minimum simulator version** (#11215).
  `engine_version` now also takes `">=MAJOR"` or `">=MAJOR.MINOR"`, met by
  that version or a newer one and checked everywhere the exact pin is: the
  local probe, the `batch` pre-submit image-manifest check and the post-run
  report comparison. A missing or unreadable version still fails closed. A
  `klt` without this form (0.10.11 included) rejects it as invalid, so update
  off-host runner images before using it there.
