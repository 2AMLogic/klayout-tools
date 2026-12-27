- **`klt place-and-route` fences a module's cells by glob, and an enforced
  `region_um` can be a guide instead of a fence** (#11289; additive -- one
  optional request key, two response keys on guide groups only, no
  `schema_version` change). `instance_groups[].enforce_region: true` required
  exact instance names, so a region over one module of a synthesized netlist
  meant listing every cell. An enforced group's `instances` may now be globs
  such as `"u_child_0/*"`: they expand against the linked instances before
  anything is placed, matching the names the response already reports
  (`<child instance>/<cell>` for a netlist that keeps its hierarchy; `klt
  synthesize` keeps it). A pattern that matches nothing, or a cell matched by
  two fence groups, fails the floorplan stage with a `PlaceAndRouteError`
  naming the group and the pattern or cell. The new optional `region_type`
  selects `"fence"` (the default, unchanged: OpenDB `EXCLUSIVE`, DEF `FENCE`,
  and the run fails when the final DEF has a member outside) or `"guide"`
  (OpenDB `SUGGESTED`, DEF `GUIDE`): a guide pulls its members toward the
  rectangle but never fails the run for an outside cell; its response echoes
  `region_type` and adds `inside_fraction` next to `within_region`. Measured
  on OpenROAD `26Q3-1510-g6cb3f2b704`, global placement placed a two-child
  sky130 fixture's guide groups at the sites the fence run chose; the docs
  state that as an observation, not a contract. Fences are installed before
  guides, so a cell a fence claims is left out of a guide that also names it.
  A request with neither a glob nor a guide emits the script it did before.
  `docs/cli/place-and-route.md` no longer says the DEF names are flattened.
