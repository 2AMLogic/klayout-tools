- **`klt drc --negative-control` accepts a fixture drawn under its own top
  cell name** (#8218): `--top` describes the layout under test, but both
  engines replayed it on the known-bad fixture too, so a generic fixture
  whose top cell was not called what `--top` named failed the whole run with
  `top cell not found in stream: <TOP>` -- an error that read as a wrong
  `--top` on the real input. A fixture without the `--top` cell but with
  exactly one top cell of its own is now checked on that cell, and the
  `negative_control` block records it as an optional `"top"` key (absent
  when `--top` is not given or the fixture has that cell, so existing
  reports and their `--check --rerun` are unchanged). Every other error of
  the fixture run keeps its `error.code` and gains a
  `negative control '<path>': ` message prefix; only
  `negative_control_failed`, which already names the fixture, is unchanged.
  Additive; no `schema_version` bump.
