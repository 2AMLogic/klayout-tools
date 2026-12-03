- **`klt gen-compose` pad-vs-pitch rejections measure the pad the writer draws** (#8819, 2026-12-03).
  The conflict message rebuilt every landing pad from a second size calculation that re-applied the
  0.42 µm default over a smaller `routing.landing_pad_size_um` override, so a legal pad was blamed
  for a backbone-only spacing miss and the message recommended the override already in use. The
  diagnostic now uses the writer's box for each drop. A backbone-only violation keeps the
  generic spacing message. A pad conflict names the drop that violates clearance and reports its
  drawn size, including deck floors and cut-array growth. Default and minimal-ladder pads keep
  their existing sizing rules. When a landing pad misses the required spacing to an already-routed
  net, the automatic router can retry the leg on a higher metal layer and complete a route that
  previously failed. A net pinned to the conflicting layer still reports the pad-spacing violation.
