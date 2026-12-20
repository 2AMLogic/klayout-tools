- **`klt place-and-route` warns before routing when the signal range closes
  the cells' pin access** (#10010, additive — no `schema_version` bump). A
  `library.route_layers` cap that starts two or more layers above the pin
  layer (`met2`-`met5` over sky130hd's `li1` pins) makes OpenROAD reach
  every such pin by stacking vias through the closed layer, and its
  global-route guides stop reaching all of them -- on one ~124k-instance
  block `detailed_route` then aborted with `DRT-0218` (#10008) after the
  whole flow had already run. The command now reads the resolved cell LEF
  before the first stage and writes a warning to stderr naming the range,
  the closed layer, an example cell and pin, and the wider range that
  restores access; the same string joins the response's `warnings` array
  and, when the `route` stage fails with `DRT-0218`, the `error.message`
  as a `-- possible DRT-0218 cause` clause. It is a warning, never a
  refusal: both live probes under `met2`-`met5` (18 and 1,056 cells,
  OpenROAD `26Q3-1510-g6cb3f2b704`) routed to zero violations. Each
  platform's default range, which reserves exactly one layer below the
  range for pin access, is never flagged, and the `io.layer_h`/`io.layer_v`
  range check (#2473) is unchanged. See "Standard-cell pin access below
  the signal range" in `docs/cli/place-and-route.md`.
