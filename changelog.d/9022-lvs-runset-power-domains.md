- **`klt lvs` with `engine: "klayout-runset"` grades
  `options.power_connectivity.domains`, so a multi-supply-domain design
  compared against a SPICE reference can reach
  `power_connectivity.status: "match"`** (#9022, additive — `schema_version`
  unchanged). #9021 made the runset engine accept `options.power_connectivity`
  but refuse `domains` (#8996) rather than accept and ignore it, so such a
  design could only use `expected_nets` or opt out to `unchecked` with
  `false`. The engine now parses `domains` with the `klayout` engine's own
  parser — same shapes, same error text, before the runset is launched — and
  hands it to the same power/ground walk: the instances a `domains` entry
  claims are graded against the entry's net (it wins over `expected_nets` for
  them), the instances no entry claims are graded as before, and a wrong
  declared net is `power.unexpected_pin_net` carrying the entry's
  `domain_index`. The block carries the same additive members as the
  `klayout` engine's for the same rows — a finding's `domain_index`, the
  `power.merged_domains` rule and `unmatched_domains` (entries whose glob
  matched no extracted instance) — and is unchanged for every request without
  `domains`. The value is echoed verbatim in `options` and replays through
  `--check --rerun`; the block still never alters the report's `status`. See
  `docs/cli/lvs.md`, "klayout-runset" and "Several power domains: `domains`".
