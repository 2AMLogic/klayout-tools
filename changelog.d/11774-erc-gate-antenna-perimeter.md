- **`klt erc` can grade the gate role's own antenna rule** (#11774). A spec
  `gate_antenna` object grades `stackup[0]` on poly perimeter × film thickness /
  gate area (sky130 `.poly.1`: limit 50, 0.180 µm; or caller-supplied cited
  values), per drawn poly polygon; a violation reaches `antenna_verdict`,
  `status` and exit 3, with remedy `perimeter_reduction`. Without it, verdicts
  are unchanged, and a `--pdk` run now names the gate rule it did not evaluate
  in `antenna_rules_not_evaluated`.
