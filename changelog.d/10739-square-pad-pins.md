- **`klt pex --resistance-network` writes separate pins for the labels on a
  square pad once their solved route is verified** (#10739, additive —
  `schema_version` unchanged). A label on metal exactly as wide as tall has no
  cross section and attaches at a point, and #10735 kept every such net joined
  as `equal_span_label`. The net is now solved once more with a 0.5 µm square
  probe at each point, about the smallest touch a contact makes: within 30 % on
  every pin pair the pins are separate (a 60 µm pad with a 2 × 100 µm wire reads
  5.02 Ω where an independent sheet solution gives 4.70 Ω, and a
  `--tie-declared-pins` tie between declared pins gives way to the route).
  Otherwise the net stays joined and `network.pin_labels.reason` is
  `spreading_mesh_reduced` (the mesh around the point was cut back by its cell
  budget) or `point_label_spreading` (the spreading out of the point moved a
  pair by more than 30 %, as for two labels on one 20 µm pad: 0.34 Ω against
  0.14 Ω). `equal_span_label` is no longer reported.
