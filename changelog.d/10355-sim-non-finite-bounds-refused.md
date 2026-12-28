- **`klt sim` refuses a non-finite `measurements[].limits` bound before any
  corner starts** (#10355). The request loader accepts the `NaN`, `Infinity`
  and `-Infinity` literals, and they passed the #10228 type check: a `NaN`
  bound graded *every* value `pass` (every comparison against `NaN` is false)
  and the report echoed the bare `NaN`/`Infinity` tokens, which a strict JSON
  parser rejects. A non-finite `limits.min`/`limits.max` now raises
  `SimError` (exit 1) naming the measurement, the field and the value -- under
  `--dry-run` too, and on `analysis_steps[].measurements[]` and a step
  request's top-level measurements as well. `measurements[].plausible_range`
  and `options.node_voltage_bounds` apply the same finite-number rule through
  their shared validator. Finite and supply-relative bounds are unchanged, and
  an integer too large to convert to a float is refused like the literals.
  Docs: `docs/cli/sim.md`'s "Measurement limits" and "Plausibility bounds"
  sections.
