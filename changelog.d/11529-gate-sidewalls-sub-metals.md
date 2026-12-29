- **`--parasitics-file` declares gate-to-contact coupling and conductors
  below the first metal** (#11529). A `gate_sidewalls` row charges a
  transistor's gate edge against the contact conductor beside the channel
  (a `metals` index, a `sub_metals` level or `"contact"`) with no
  `--critical-net` selection; the report lists `["gate", <role>]` in
  `cross_layer_pairs` so it is never confused with a `poly` row. A
  `sub_metals` level binds a conductor below `metals[0]` with its R, C and
  the cut layers joining it to `poly`, the source/drain regions, a metal
  or another level, and is usable as a coupling role; it works with
  `--deck` too. A file declaring none of the new keys, and every built-in
  deck, extracts exactly as before. A file with
  `sub_metals` also supplies connectivity to `klt pex --device-only-leg`,
  and beside `--deck` `klt extract` accepts it without `--parasitics`;
  such a level on a layer the curated deck already reads, or with a FinFET
  `--deck`, is refused.
