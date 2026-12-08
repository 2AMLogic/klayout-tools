- **`klt place-and-route`'s post-route corner sweep now reads `macros[].lib`
  at every swept corner** (#9340, additive — no `schema_version` change, no
  field added or removed). The combined all-corners session and each
  per-corner session loaded only the standard-cell Liberty per corner, so a
  hard macro declared with `lib` was an untimed black box in every swept
  corner's `setup_slack_ns`/`hold_slack_ns`, TNS and library-limit
  verdicts. Each corner's `read_liberty -corner` is now followed by one
  `read_liberty -corner <name> <macro lib>` per macro that declares a
  `lib`, in request order, resolved with the rule the stage scripts already
  use (exact corner, then `"default"`). A request with no `macros`, or none
  declaring a `lib`, gets a byte-identical sweep script. **New hard error:**
  a macro `lib` with no entry for a swept corner and no `"default"` now
  fails with `PlaceAndRouteError` naming the macro and the corner, before
  the sweep launches. A request that keyed a `lib` for `pdk.corner` only
  and swept every shipped corner ran before, with the macro untimed at
  every other corner. To migrate, add the corner's macro liberty, key one
  entry `"default"`, or scope `pdk.sweep_corners` to the corners the macro
  is keyed for.
