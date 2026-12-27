- **`klt pex --resistance-network` writes separate pins for the labels on a
  square pad once their solved route is verified** (#10739, additive —
  `schema_version` unchanged). A label on metal exactly as wide as tall has no
  cross section and attaches at a point, and #10735 kept every such net joined
  as `equal_span_label`. The split now checks every terminal pair, including
  paths to devices, against lower and upper bounds for 0.5 µm square probes.
  A 60 µm pad with a 2 × 100 µm wire reads 5.02 Ω where an independent
  sheet solution gives 4.70 Ω. The route replaces any tie between those declared pins.
  A refused split keeps the joined network and any ties. The report uses
  `spreading_mesh_reduced` for a cut-back mesh, `point_label_spreading` for a
  pair outside the 30 % tolerance at either bound, `point_probe_unavailable`
  for an unavailable reference, or the graph's solve failure reason.
