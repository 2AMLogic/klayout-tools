- **`klt gen-compose` warns when a route runs through another net's metal inside a `generator_report` block** (#9620, 2026-12-09).
  A leg landing on a nested composition's interior pin crosses whatever that block drew between its edge and the pin.
  The block-interior check (#1527) covers `blocks[].cell` blocks only, the own-block spacing check (#1904) skips every
  shape a route overlaps inside a `generator_report` block (an overlap with unreported dummy metal is not a short), and the
  net-contact backstop (#9605) compares drawn route geometry only, so the leg composed `routed: true` with an empty
  `warnings[]` while `klt extract` read both net labels on one node. `compose()` now attributes each block polygon a leg
  touches or overlaps through the block's reported `ports[]` (layer, position, `net`) and appends one `warnings[]` entry per
  net, block, layer and other net when that metal belongs to a different net than the pin the leg serves, naming both nets,
  the block and its port, the layer and a location in µm. Metal of the leg's own net, metal no port lies on (dummy metal),
  and `blocks[].cell` blocks raise nothing. It is a warning, never a refusal; the only JSON change is an additive string in
  `warnings[]`.
