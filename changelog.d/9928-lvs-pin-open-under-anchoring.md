- **`klt lvs` reports `pin.open` for an open top-level pin under `options.anchor_top_level_pins` too, and marks that pin's refused anchor** (#9928, 2026-12-15, additive — `klt lvs` `schema_version` unchanged; no new option, status, exit code or `mismatches[].category`; one new optional `details` key on `hints.rejected`).
  Issue #9194's check stood down for a pin whose anchor the comparer had
  refused, so with anchoring on a cut top-level wire was reported only as
  that refusal: a `hints.rejected` entry whose description blamed a permuted
  bus and advised `anchor_top_level_pins: false` -- the setting that, on a
  large regular array, leads back to the unanchored compare that reaches no
  verdict. The check now runs after the compare whatever anchoring did, so
  the cut pin keeps its `severity: "error"` `pin.open` entry (`net` naming
  both pin nets, `details.pin` the pin) and the report states the open
  specifically; an anchored cut therefore reports one more error than
  before. The refused anchor's `hints.rejected` entry stays beside it, since
  the comparer did refuse the assertion, and carries `details.pin_open:
  true` beside `anchored_top_level_pin` with a description naming the open
  pin as the reason and pointing at the `pin.open` entry: no permuted bus,
  no advice to switch anchoring off. An anchor refused for any other reason
  (a permuted bus on a black-box macro) is unchanged and gains no
  `pin.open`; `pin_open` is what tells the two apart. A request without
  anchoring is unchanged. See `docs/cli/lvs.md`, "Top-level pin anchoring"
  and "`pin.open`".
