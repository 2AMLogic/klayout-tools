- **`klt lvs`: `options.derive_net_anchors` keeps a defect's anchors local to the defect** (#9179, 2026-12-06, behaviour change on defective layouts only — `klt lvs` `schema_version` unchanged; no new option, status, exit code or `mismatches[].category`).
  The connectivity refinement (#9146) is global: a cut wire puts its two
  pieces in classes the other side lacks, every vertex next to them differs
  the next round, and on a circuit whose supply nets touch every cell the
  difference withdraws every anchor. On the GF180 256×32 SRAM one 100 nm cut
  in the top-level `CLK` wire took `derived_net_anchors.pair_count` from
  1,863 to 0, and the unanchored compare reached no verdict in 60 minutes.
  In each refinement round a class holding different numbers of vertices on
  the two sides now contributes no edge to its neighbours' signatures, so
  the tear costs the cut wire, what it touches and whatever only it could
  tell apart their anchors, and nothing else. On that macro the same request
  derives 1,862 of the 1,863 pairs in 37 rounds and the compare finishes in
  seconds. An intact layout is unchanged: two circuits that refine alike
  give every class the same count, the rule never fires, and the pairs and
  `rounds` are identical (the intact macro: 1,863 pairs, 37 rounds, pair for
  pair). **The verdict on that cut is `match`, not `mismatch`**, and the
  rule is not what decides it: the labelled `CLK` stub keeps its pin and
  touches nothing, `kdb.NetlistComparer` pairs the internal piece with the
  reference `CLK` and raises no finding for the pin-only net (issue #9194).
  Before this change the same request never returned a verdict at all, so a
  defective macro of this size that used to hang now compares `match`. Until
  issue #9194 lands, set `options.anchor_top_level_pins: true` on such a
  request — the same cut then reports `mismatch` (exit 3) with the refused
  `CLK` pin anchor — or read `net_correspondence` for a `pin: true` row
  whose `reference` is `null` before trusting a `match`. See
  `docs/cli/lvs.md`, "Derived net anchors" and "A large array from GDS".
