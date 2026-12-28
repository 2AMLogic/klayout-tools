- **`klt gen-compose` pad-vs-pitch rejections measure the pad the writer draws** (#8819, 2026-12-03).
  The conflict message rebuilt every landing pad from a second size calculation that re-applied the
  0.42 µm default over a smaller `routing.landing_pad_size_um` override, so a legal pad was blamed
  for a backbone-only spacing miss and the message recommended the override already in use. The
  diagnostic now uses the writer's box for each drop. A pad that overlaps an existing route on the
  primary layer reports its drawn size, location and zero pitch. A backbone-only violation keeps
  its crossing or spacing message. Pad measurements include deck floors and cut-array growth.
  Default and minimal-ladder pads keep their existing sizing rules. Automatic routing keeps the
  same higher-layer retries, including when grid rounding changes which part of the leg the
  diagnostic names.
