- **`klt signoff` grades a declared gap on T1 item 7** (#9559, `klt signoff`
  T1 item 7; additive — **no** `schema_version` bump, no new field, no new
  reason string): for a `mixed-signal` block item 7 is "post-layout
  re-verified with the digital block in place", which no `klt` verb can
  evidence — a `klt pex` of the analog cell alone is an honest result for
  the block *without its neighbour*. A manifest now declares that shortfall
  under a `spec_rows` key of item 7's own (`"7"`, or `"7.analog"` /
  `"7.digital"`), in the gap forms item 5 already used: the free-text
  string, or the justified object with a reason, a hash-bound rationale and
  the issue that would close it. Item 7 then grades `unmet` /
  `partial_coverage` with `detail.declared_gaps` or `detail.justified_gaps`
  and every cited `pex` report still graded and named under
  `citations_graded`; a justified gap is counted in
  `t1_justified_gap_count`, is reported as a
  `justified_gap_without_issue_link` finding when it names no issue, and an
  unreadable or changed rationale grades
  `justified_gap_rationale_unreadable` / `justified_gap_rationale_stale`. A
  malformed declaration is `invalid_evidence` for item 7 only, and under a
  `corner_box` a satisfied box no longer carries the item to `met` over a
  declared gap. The declaration **records** the missing claim and never
  satisfies it (operator ruling on #5858, 2026-11-17). A manifest that
  declares no `spec_rows` key of item 7's renders exactly as before, so
  `--check` sees no drift; a non-gap row declared for item 7 now grades by
  item 5's rules (uncovered -> `partial_coverage`). Documented in
  [`docs/cli/signoff.md`](docs/cli/signoff.md)'s "Item 7: a declared gap
  records the claim it cannot make" section and in
  [`docs/design-evidence-tiers.md`](docs/design-evidence-tiers.md) T1 item 7.
