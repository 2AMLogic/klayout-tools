- **`klt gen-compose` now warns when a route runs through the metal of a nested block's internal net, which the block names only by a text label** (#9628, 2026-12-09).
  The block-interior warning (#9620) attributed a block polygon through the block's reported `ports[]` alone. A nested
  composition's *internal* nets, routes it drew but never promoted to a `pins[]` entry, are named only by the text label
  `klt extract` reads a net from, so a leg crossing that metal composed `routed: true` with an empty `warnings[]` while
  `klt extract` read the leg's label, the pin's and the internal net's on one node (measured on a real `ra | rb | rc`
  child with an unpromoted `MID`: `merged_net_labels` was `CHAIN|IN|MID`). When no reported port names a polygon the leg
  touches, `compose()` now reads the block's own text labels on the label layer the PDK pairs with the layer the leg is
  drawn on and attributes the polygon to the label lying on it. The entry keeps its shape and names the other net, with
  `a text label inside the block, not a reported port` where a port would be named. A port on the polygon still wins
  over a label, a label on another plane names nothing, and metal no port or label lies on stays quiet. A warning,
  never a refusal; the only JSON change is an additive string in `warnings[]`.
