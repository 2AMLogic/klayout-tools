- **`klt drc --engine klayout` can report `clean` for a deck that declares a
  rule category only when it fires** (#8979, additive — `schema_version`
  unchanged, no new flag or request field): such a deck (global density
  rules are the common shape) declares nothing on a layout that passes, so
  `--expect-rule-categories-file` failed it as `missing` while a
  `--negative-control` alone left it `coverage_unknown` (exit 4). When the
  exact-set manifest and a negative control that passes are given in the
  same run, a manifest name the report did not declare is now accepted if
  the control fired it (`negative_control.rules_found` — the same deck, the
  same options). The assertion is then satisfied, the name counts as
  checked (`coverage.rules_checked`), zero findings give `clean` (exit 0)
  and `coverage_assertion` records the evidence as the additive, sorted
  `proven_by_negative_control` list (absent whenever empty, so every other
  report is byte-identical). Unchanged: a missing name the control did not
  fire and any unexpected name still fail (exit 1); the count form
  `--expect-rule-categories` takes no evidence from a control; a control
  without the manifest still leaves the run `coverage_unknown`; a
  tolerated-error run is never satisfied; a narrowed GF180 selection is
  still gated. `--check --rerun` replays the recorded control, so such a
  `clean` report re-verifies as `match`. The manifest for such a deck must
  be written by hand from the deck's own `output(...)` calls —
  `--list-rule-categories` lists nothing for it — and reviewed
  independently. See `docs/cli/drc.md`, "Engine" → `"klayout"`.
