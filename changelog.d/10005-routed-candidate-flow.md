- **Macro-packing candidates are validated through real routing** (#10005,
  Phase 4 of #8890, second increment). A case manifest may declare the flow
  its legal candidates are fed through: `connectivity[]`, the connections to
  route, `router`, the `klt gen-compose` `routing` object, and `checks`, the
  project checks on the routed stream (`drc`, `lvs`). The new
  `scripts/route_macro_packing.py` tries the search's candidates best first:
  `klt gen-compose` routes each at its explicit coordinates, every net must
  be drawn and land on its pins, the stream must place each block where the
  candidate said, and the declared checks must pass. It reports the first
  candidate that clears every stage with everything needed to replay it, or
  `route_rejected` with the stage that rejected each one. New outcomes
  `verified_routed`, `routed_unchecked` and `route_rejected` join the search's
  `verified_geometry`, `budget_exhausted` and `proven_infeasible`; a case
  without a flow keeps its geometry outcome. `scripts/compare_macro_packing.py`
  records every benchmark row by design family with its open area, 3% and
  routed verdicts, runtime and failures, and
  `scripts/validate_routed_witness.py` validates the GF180 CryoChar routing
  record against pin entry, connectivity, power-grid clearance, DRC and
  parasitic limits. See `benchmarks/macro-packing/routed-candidates/README.md`
  and `benchmarks/macro-packing/routed/cryochar-witness/README.md`.
