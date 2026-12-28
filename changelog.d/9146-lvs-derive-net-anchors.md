- **`klt lvs`: `options.derive_net_anchors` derives net anchors from the
  circuits it compares** (#9146, 2026-12-06, additive — `klt lvs`
  `schema_version` unchanged; new request option, new optional top-level
  response field and one new `mismatches[].category` value
  `topology.net_anchors_derived`).
  A regular array of identical instances leaves `NetlistComparer` with nets
  it cannot tell apart, and a full-macro compare reaches no verdict. The
  existing fix is a `hints.same_nets` pair list, but an unnamed layout net is
  addressable only by the `$<cluster id>` expanded name its own extraction
  assigns, which no reusable request can state before the run. With
  `"derive_net_anchors": true` (`"engine": "klayout"` only, default off) the
  compare derives the anchors itself from the two prepared top circuits: a
  joint connectivity refinement seeded by the top-level pin names both sides
  declare, in which MOS source/drain, both terminals of a two-terminal
  passive and each `hints.equivalent_pins` group share one role. A class
  holding exactly one net on each side is asserted with
  `NetlistComparer.same_nets(..., must_match=True)` after the request's own
  declarations, bindings and pin anchors, whose endpoints it leaves alone;
  ambiguous and unmatched classes are left to KLayout, which still decides
  the verdict, so a defective layout (a cut wire) is compared on its own.
  The response gains a top-level `derived_net_anchors` block (`enabled`,
  `method`, `pairs`, `pair_count`, `skipped_occupied_count`,
  `ambiguous_class_count`, `unmatched_class_count`, `rounds`) and an
  `options.derive_net_anchors: true` echo, both present only when the option
  was on, and a run that asserted at least one pair adds a
  `severity: "warning"` `topology.net_anchors_derived` entry.
  `same_nets_applied` stays the caller's own declarations. A derived pair the
  comparer refuses is a `hints.rejected` entry carrying
  `details.derived_net_anchor`. `--check --rerun` replays the opt-in and
  derives its own pairs. A non-boolean value, or `true` on the netgen engine,
  is an application error (exit 1). A request without the option produces a
  byte-identical report.
