- **`klt lvs`: `options.compare_timeout_s` also bounds the
  `options.derive_net_anchors` refinement** (#9163, 2026-12-06, additive —
  `klt lvs` `schema_version` unchanged; no new option, status, exit code or
  `mismatches[].category`).
  The connectivity-derived anchors (#9146) were refined before the guarded
  compare, outside the region the deadline bounded, so a request setting
  both options could spend unbounded time deriving and never reach the
  documented `compare.timeout` / `status: "inconclusive"` outcome. The
  budget now covers both, per compare pass: the first pass, each
  `parameter_tolerance` re-pass and the repeated-label retry each get a
  fresh budget for their own refinement plus compare. The refinement
  observes the deadline in-process between its phases -- after each circuit
  graph is built, at the start of every refinement round, before and after
  pair collection, and when the derivation returns -- and the compare
  runs on what is left. The check is not preemptive: a run overruns the
  deadline by at most its longest unchecked phase. A refinement that outlives
  the budget reports `compare.timeout` and `status: "inconclusive"` (exit 4)
  as a compare that ran out of time does, without launching a compare; in the
  optional repeated-label retry it keeps the first pass's
  `status: "mismatch"` (exit 3) with no `compare.timeout` entry. A compare
  that times out after a derivation reports `details.timeout_s` as the
  requested budget and `details.elapsed_s` for derivation plus compare. A request
  without `derive_net_anchors`, or without `compare_timeout_s`, is
  unchanged. See `docs/cli/lvs.md`, "Derived net anchors" and
  `options.compare_timeout_s`.
