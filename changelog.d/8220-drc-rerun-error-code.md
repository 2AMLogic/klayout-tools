- **`klt drc --check --rerun` forwards `error.code` on a failed replay** (#8220,
  2026-11-30, additive — `schema_version` unchanged): a coded `DrcError` raised
  during a rerun (a recorded negative control that no longer flags, for
  example) reached the JSON error envelope without the `error.code` a fresh run
  emits for the same failure, so a caller branching on the code saw it vanish
  depending on which path reported. The rerun wrapper now forwards the
  exception's fields like the fresh-run handler does; the exit code (`1`) and
  message are unchanged, and an uncoded error still emits no `code` key.
