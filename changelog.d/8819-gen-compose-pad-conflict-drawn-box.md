- **`klt gen-compose` pad-vs-pitch rejections measure the pad the writer draws** (#8819, 2026-12-03).
  The conflict message rebuilt every landing pad from a second size calculation that re-applied the
  0.42 µm default over a smaller `routing.landing_pad_size_um` override, so a legal pad was blamed
  for a backbone-only spacing miss and the message recommended the override already in use. The
  diagnostic now uses the writer's own landing-pad box (override, deck floors, the
  `routing.minimal_ladder` intermediate floor and cut-array growth included): a backbone-only
  violation keeps the generic spacing message, and a pad conflict reports its real drawn size.
  Route acceptance and the default and minimal-ladder sizing are unchanged.
