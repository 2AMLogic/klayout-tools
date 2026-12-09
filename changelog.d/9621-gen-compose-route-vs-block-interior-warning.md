- **`klt gen-compose` warns when a leg's drawn route metal meets another net's metal inside a placed block** (#9621, 2026-12-09).
  The #9605 backstop compares route metal with route metal, so a leg drawn over a nested block's own
  strap of a different net (a top-level `VDD` leg across the block's `GND` strap on the same layer)
  still composed `routed: true` with an empty `warnings[]` while `klt extract` read `GND|VDD` as one
  node. After the route-vs-route pass, `compose()` now also extracts each placed block the first time
  a drawn route comes within its bounding box, names the block's nets through its declared `ports[]`,
  and appends one `warnings[]` entry per route net, block, block net and layer where the route metal
  touches or overlaps a block net the route's net does not name as a pin, naming both nets, the layer
  and a location in µm. Only declared block nets are flagged (interior metal no port reaches stays
  quiet), nets sharing a literal pin stay exempt, and so does a block net the block labels like a pin
  the leg serves. It complements #9620's port-position attribution: a net, block and layer that check
  already reported is not repeated. It is a warning, never a refusal; the only JSON change is an
  additive string in `warnings[]`. The sky130 5T OTA golden fixture now reports two
  entries: its `VOUT` route runs through the diff pair's `Q2` source and drain columns, tying both to
  `VOUT` in the extracted netlist -- a real short the fixture's metrics never checked.
