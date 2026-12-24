- docs: The `klt place-and-route` guide names the pin-flange tip class: a
  `VIA_VIA12` landing pad's overhang on a standard-cell pin cuts the pin's
  own flange edge to a tip edge, or faces another part of the same cell, so
  two library pins fail `M1.S.2`/`M1.S.4`. It is recorded as an accepted
  remainder of a routed stream, with the fixture
  `tests/test_place_and_route_via_tip_pin_flange.py`: `tip_check` reports
  the three marker shapes with their `via_pad` flags, `via_pad_trim` leaves
  every one, and the packaged deck agrees before and after. A `tip_check`
  marker with `via_pad: false` says only that no `VIA_*` pad edge is in the
  pair (#11090).
