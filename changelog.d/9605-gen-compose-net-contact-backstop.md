- **`klt gen-compose` warns when two distinct nets' drawn route metal touches or overlaps** (#9605, 2026-12-09).
  The route-vs-route check (#1057) compares each leg only against the footprints earlier legs
  registered, so metal a routing path drew without registering it composed `routed: true` with an
  empty `warnings[]` while `klt extract` read two net labels on one node. After every leg is drawn,
  `compose()` now also unions the final drawn route geometry per declared net and layer (backbones,
  via-ladder landing pads, stub-widen boxes) and appends one `warnings[]` entry per net pair and
  layer that meets, naming both nets, the layer and a location in µm. Nets sharing a literal pin
  stay exempt; a clean composition (the golden sky130 5T OTA included) gains no warning. It is a
  warning, never a refusal, and covers drawn route geometry only: block-internal metal and
  label-only merges remain `klt extract`'s job. The only JSON change is an additive string in
  `warnings[]`.
