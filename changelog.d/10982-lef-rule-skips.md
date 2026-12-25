- **`klt place-and-route` reports the technology-LEF rules OpenROAD skips**
  (#10982). OpenROAD reads a layer `PROPERTY LEF58_*` rule it does not support,
  or whose value it cannot parse, by printing `[WARNING`/`[INFO ODB-NNNN]
  unsupported … property for layer …` or `parse mismatch in layer property …`
  and carrying on, so a block could be routed without a rule its own LEF states
  while the response said `status: "ok"`. Every response now carries
  `lef_rule_coverage`, a version 1 checked-work block for the `lef_rule_skips`
  scope: each skipped rule is listed once by layer, property and warning code,
  deduplicated across stages and recovered from the retained `openroad-logs` on
  `--resume`. `status` is `ok_partial` (exit `0`, not the unconditional success
  word; `klt signoff` grades it `partial_coverage`) when a rule was skipped and
  `ok` otherwise, and a `warnings` entry names the rules. The new
  `request.fail_on_skipped_lef_rule` (default `false`) makes a skipped rule an
  error instead: exit `1`, `error.code: "lef_rule_skipped"`, naming each rule.
  `klt eval`'s default `place-and-route` gate, which the digital fleet now
  uses in place of its `status == "ok"` threshold, passes `ok_partial` and
  lists the rules in the new `gates[].skipped_rules`.
  The metal-density `coverage` declaration is unchanged. Measured on the real
  installs (OpenROAD `26Q3-1510`): sky130 and sg13g2 disclose nothing and stay
  `ok`; gf180mcu's tech LEF states `LEF58_EOLENCLOSURE` on `Via1`–`Via4` that
  the router does not enforce, so gf180mcu runs now report `ok_partial` naming
  those four rules. Only the skips are known — `full` on this scope means no
  rule was *disclosed* as skipped, never that every LEF rule was enforced. See
  `docs/cli/place-and-route.md`, "Technology-LEF rules OpenROAD skips".
