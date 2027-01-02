- **`place-and-route` reports ASAP7 V3 cuts that still fail `V3.M4.AUX.2`
  on a repaired M4 landing** (#12601). An M3 → M5 stack whose M4 pad is
  taller than its 24 nm V3 cut fails the packaged deck's exact-width rule
  before and after the merge's repairs, while `m4_grid_repair` counted the
  pad `repaired` (its own `M4.AUX.1`/`AUX.2`/`W.3` markers were cleared) and
  `power_stack_repair` read `"repaired"` too, so no report field named the
  failure. `m4_grid_repair` now carries `v3_landing_check`, in the `route`
  response and `--from-def` alike: the deck's own expression measured once
  over the merged M4 and V3 after the bands are drawn, with `rule`, `cuts`
  (each affected V3 cut counted once), `edges` (the deck's marker count) and
  a capped `markers` list of cut boxes. A non-zero count also adds a
  `warnings` entry, and `--from-def --format text` prints the check. The
  geometry is unchanged and so are `targets`/`repaired`/`left`: `repaired`
  is documented as a statement about the three M4 grid families, not a deck
  verdict for the landing. Off ASAP7 the pass and the check stay skipped
  and the GDS byte-identical.
