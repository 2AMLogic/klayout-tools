- **`klt lvs` reports a top-level pin that is open on the layout side while its reference pin is wired** (#9194, additive — `klt lvs` `schema_version` unchanged; one new `mismatches[].category` value `pin.open`, and a verdict change for a layout-side open).
  `NetlistComparer` pairs nets by topology and leaves a pin-only layout net
  unmatched without a finding: a cut in a top-level wire leaves a labelled
  stub that keeps the pin and touches nothing, the reference's same-named pin
  net pairs with the other fragment of the wire, and the rest of the circuit
  still matches — so the run reported `status: "match"` (exit 0), with or
  without `options.derive_net_anchors`, and the open pin showed only as a
  `net_correspondence` row with `"reference": null`. After the compare,
  `"engine": "klayout"` (only) now reads the two compared top circuits and
  reports one `severity: "error"` `pin.open` entry per top-level pin name both
  sides declare exactly once whose layout net touches no device terminal and
  no subcircuit pin while the reference pin's net touches at least one:
  `side: "layout"`, `net.layout`/`net.reference` naming the two nets (the two
  name keys, no ids) and `details.pin` naming the pin as the reference spells
  it. `status` is then `"mismatch"` (exit 3), so a layout that used to pass on
  such an input now fails. A pin open on both sides (an unused input) stays a
  match; a reference pin open where the layout pin is wired is left to
  `options.anchor_top_level_pins`. Names pair case-insensitively, and a name
  declared twice on one side, a pin without a net or a repeated-label family
  is skipped, as for pin anchoring. With `options.anchor_top_level_pins` on,
  the comparer's own refusal of that pin's anchor is reported once as
  `hints.rejected` and no `pin.open` repeats it. A `compare.timeout` run stays
  `inconclusive`. See `docs/cli/lvs.md`, "`pin.open`".
