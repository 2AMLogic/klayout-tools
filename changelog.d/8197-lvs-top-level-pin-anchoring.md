- **`klt lvs` reports whether top-level pin anchoring ran in a named
  `top_level_pin_anchoring` block** (#8197, 2026-11-30, additive — `klt lvs`
  `schema_version` unchanged): `options.anchor_top_level_pins` in the
  response is the request echo (`null` when the option was omitted), so that
  a committed report round-trips back into the request it came from on
  `--check --rerun`; it could not answer "did anchoring run?", and the only
  trace of the outcome was the informational
  `topology.top_level_pins_anchored` entry in `mismatches[]`. A consumer
  asserting that anchoring ran — the property that stops a bit-reversed
  boundary bus on a black-box macro from comparing clean (#2692) — had to
  pin that entry's presence and `details.pin_count`. The new always-present
  top-level block `{"enabled": <boolean>, "anchored_pin_count": <integer>}`
  states it directly: `enabled` is the option as resolved (the caller's
  boolean, else the form-dependent default — on for
  `reference.form: "gate-level-verilog"`, off for every other form; always
  `false` on `"engine": "netgen"`, which cannot anchor), and
  `anchored_pin_count` is how many top-level pin names were asserted as
  compare anchors for the reported pass — the same number as the disclosure
  entry's `details.pin_count`, `0` when enabled but no pin name is declared
  on both sides. `options.anchor_top_level_pins`, the disclosure entry and
  every verdict are unchanged; `--check --rerun` does not report drift for a
  report committed before the block existed. The block is omitted on
  `"engine": "klayout-runset"`, which has no such option.
  `examples/signoff/lvs.json` is regenerated to carry it.
  `docs/schemas/lvs-response.schema.json` describes the block.
