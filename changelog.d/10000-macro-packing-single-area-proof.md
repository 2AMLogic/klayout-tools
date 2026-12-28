- **The macro-packing search takes its core-area proof once** (#10000). The
  hierarchical driver's area proof now covers both the case and each distinct
  flattened assignment, so the fixed Phase 1 search no longer repeats the
  occupied-area sum: a case without variants, where the planner hands back the
  case itself, measured every footprint twice, and a case without a core
  measured all of them for a bound it never compared. Outcomes, both proof
  messages, admission order and attempt accounting are unchanged. The seeded
  CryoChar and interlock benchmarks replay to the same placement hashes,
  scores, proof text and attempt counts with the occupied-area measurements
  down from 1,080 to 540 and from 110 to 95; both baselines record the new
  source digest.
