- **`klt gen-compose`'s `routing.minimal_ladder` now also sizes the terminal pad on the
  port's own layer** (#9526). The mode (#6058) shrank a via-drop ladder's intermediate
  hop pads and left both terminal pads at the fixed 0.42 µm baseline. On a lower plane
  with no area or enclosure floor the baseline is wider than a minimum-pitch pin: on
  sky130A a 0.42 µm li1 pad over mcon on a 0.17 µm pin broke `li1.space.1` against a
  neighbour one deck-minimum away, while the leg still reported `routed: true`, and the
  `ports_from_labels` access search, measuring the same pad, refused the pin with "no
  legal landing". Neither `routing.landing_pad_size_um` (floored by the route layer's
  area rule) nor the mode itself reached that pad. With `minimal_ladder: true` the
  port-layer terminal pad is now sized to what the deck requires there — the layer's
  minimum area and width, the cut plus twice each enclosure margin, never below the cut
  itself — so a li1 pad over mcon draws at 0.17 µm. The drawing loop, the collision-check
  footprints and the landing search answer the same size. The terminal pad on the route
  layer keeps today's sizing, a deck that declares no rule for the pair keeps the
  baseline, and a pad-vs-pitch rejection under the mode names that pad as already at its
  floor instead of suggesting the override the mode rejects. With the mode omitted or
  `false` the composed output is unchanged.
